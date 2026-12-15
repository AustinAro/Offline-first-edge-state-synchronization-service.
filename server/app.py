"""
FastAPI Central Server for State Synchronization & Conflict Resolution.
Exposes /api/sync, state queries, audit history, and lifecycle endpoints.
"""

import os
import asyncio
import hmac
import inspect
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from core.diff_engine import DiffEngine
from core.idempotency import sync_payload_fingerprint
from core.models import (
    CrdtAckRequest,
    CrdtCompactRequest,
    CrdtCompactResponse,
    CrdtFieldUpdate,
    CrdtPolicyUpdate,
    SyncBatchRequest,
    SyncBatchResponse,
    SyncPayload,
    SyncResponse,
)
from pydantic import BaseModel
from server.database import GlobalDatabase
from server.postgres_database import PostgresDatabase
from server.conflict_detector import ConflictDetector
from server.agent_reconciler import ReconciliationPolicy, resolve_conflict_with_agent
from server.crdt_sync import (
    extract_observed_context,
    get_json_path,
    merge_configured_crdt_fields,
    seed_crdt_field,
)
from server.auth import (
    ServicePrincipal,
    is_production,
    require_scopes,
    decode_service_token,
    verify_sync_payload_signature,
)
from core.secrets import get_secret, load_token_signing_keyring
from core.signatures import load_node_key_registry
from server.observability import HTTP_DURATION, HTTP_REQUESTS, configure_tracing
import logging
import time
from starlette.requests import Request

logger = logging.getLogger("AgenticEdgeServer")


class ServiceTokenRevocationRequest(BaseModel):
    token: str


def allowed_origins() -> list[str]:
    raw = os.environ.get(
        "SYNC_ALLOWED_ORIGINS",
        "http://127.0.0.1:8501,http://localhost:8501",
    )
    return [origin.strip() for origin in raw.split(",") if origin.strip()]

app = FastAPI(
    title="Agentic Edge State Synchronizer",
    description="Central Server with Google Antigravity Semantic Reconciliation Engine",
    version="1.0.0"
)
app.state.reconciliation_policy = ReconciliationPolicy.load()
configure_tracing(app)

# Enable CORS for dashboard interfaces
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global DB instance
db = (
    PostgresDatabase()
    if os.environ.get("PGHOST") or os.environ.get("DATABASE_URL")
    else GlobalDatabase(os.environ.get("SERVER_DB_PATH", "global_state.db"))
)
app.state.db = db
sync_processing_lock = asyncio.Lock()


async def db_call(method: str, *args, **kwargs):
    result = getattr(db, method)(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


@asynccontextmanager
async def lock_entity(entity_id: str):
    if isinstance(db, PostgresDatabase):
        async with db.lock_entity(entity_id):
            yield
    else:
        async with sync_processing_lock:
            yield


@asynccontextmanager
async def lock_sync_and_entity(sync_id: str, entity_id: str):
    if isinstance(db, PostgresDatabase):
        async with db.lock_sync_and_entity(sync_id, entity_id):
            yield
    else:
        async with sync_processing_lock:
            yield


async def commit_state_safely(**kwargs):
    try:
        return await db_call("commit_state", **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.on_event("startup")
async def start_database():
    app.state.reconciliation_policy = ReconciliationPolicy.load()
    if is_production():
        auth_mode = os.environ.get("AUTH_MODE", "legacy").strip().lower()
        if auth_mode not in {"legacy", "service-token"}:
            raise RuntimeError("AUTH_MODE must be legacy or service-token.")
        if auth_mode == "service-token":
            try:
                _, signing_keys = load_token_signing_keyring()
            except ValueError as exc:
                raise RuntimeError("Service-token signing key configuration is invalid.") from exc
            if not signing_keys:
                raise RuntimeError(
                    "A service-token signing key of at least 32 bytes is required."
                )
            try:
                if not load_node_key_registry():
                    raise RuntimeError("At least one node signing key must be provisioned.")
            except ValueError as exc:
                raise RuntimeError("Node signing-key configuration is invalid.") from exc
    if isinstance(db, PostgresDatabase):
        await db.start()


@app.on_event("shutdown")
async def stop_database():
    if isinstance(db, PostgresDatabase):
        await db.close()


@app.middleware("http")
async def request_logging(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > 1_048_576:
        raise HTTPException(status_code=413, detail="Request payload exceeds 1 MB.")
    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - started) * 1000
    route = request.scope.get("route")
    route_name = getattr(route, "path", "unmatched")
    HTTP_REQUESTS.labels(
        request.method,
        route_name,
        str(response.status_code),
    ).inc()
    HTTP_DURATION.labels(request.method, route_name).observe(duration_ms / 1000)
    logger.info(
        "http_request method=%s path=%s status=%s duration_ms=%.2f",
        request.method,
        route_name,
        response.status_code,
        duration_ms,
    )
    return response


@app.get("/metrics", dependencies=[Depends(require_scopes("metrics:read"))])
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


async def enforce_sync_rate_limit(client_key: str) -> None:
    try:
        limit = int(os.environ.get("SYNC_RATE_LIMIT_PER_MINUTE", "120"))
    except ValueError as exc:
        raise HTTPException(
            status_code=500,
            detail="SYNC_RATE_LIMIT_PER_MINUTE must be an integer.",
        ) from exc
    if limit < 1:
        raise HTTPException(
            status_code=500,
            detail="SYNC_RATE_LIMIT_PER_MINUTE must be positive.",
        )
    allowed = await db_call("consume_rate_limit", client_key, limit, 60)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Synchronization rate limit exceeded.",
            headers={"Retry-After": "60"},
        )


@app.get("/api/health")
async def health():
    """Health check endpoint for transport layer pinging."""
    return {"status": "ok", "service": "Agentic State Synchronizer Server"}


@app.get("/api/ready")
async def readiness():
    """Readiness check that verifies persistent storage is reachable."""
    try:
        await db_call("get_entity", "__readiness_probe__")
        return {"status": "ready", "service": "Agentic State Synchronizer Server"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Persistence is unavailable.") from exc


@app.get("/api/state/{entity_id}", dependencies=[Depends(require_scopes("state:read"))])
async def get_entity_state(entity_id: str):
    """Retrieve authoritative entity record."""
    record = await db_call("get_entity", entity_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Entity '{entity_id}' not found.")
    return record


@app.post("/api/state/{entity_id}", dependencies=[Depends(require_scopes("state:write"))])
async def init_entity_state(entity_id: str, payload: Dict[str, Any]):
    """Initialize or seed an entity state."""
    state = payload.get("state", payload)
    version = payload.get("version", 1)
    try:
        record = await db_call("initialize_entity", entity_id, state, version)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return record


@app.get(
    "/api/crdt-policy/{entity_id}",
    dependencies=[Depends(require_scopes("state:read"))],
)
async def get_crdt_policy(entity_id: str):
    """Retrieve an entity's CRDT field policy and persisted metadata."""
    if await db_call("get_entity", entity_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Entity '{entity_id}' not found.",
        )
    return await db_call("get_crdt_configuration", entity_id)


@app.put(
    "/api/crdt-policy/{entity_id}",
    dependencies=[Depends(require_scopes("policy:write"))],
)
async def configure_crdt_policy(entity_id: str, request: CrdtPolicyUpdate):
    """Add immutable, explicitly opted-in CRDT field policies."""
    async with lock_entity(entity_id):
        entity = await db_call("get_entity", entity_id)
        if entity is None:
            raise HTTPException(
                status_code=404,
                detail=f"Entity '{entity_id}' not found.",
            )

        current = await db_call("get_crdt_configuration", entity_id)
        requested_fields = request.fields
        if any(
            requested_fields.get(path) != kind
            for path, kind in current["fields"].items()
        ):
            raise HTTPException(
                status_code=409,
                detail="Existing CRDT field policies cannot be removed or changed.",
            )

        new_paths = set(requested_fields) - set(current["fields"])
        next_version = current["policy_version"] + 1 if new_paths else current["policy_version"]
        initial_states: Dict[str, CrdtFieldUpdate] = {}
        try:
            for path in new_paths:
                initial_states[path] = seed_crdt_field(
                    requested_fields[path],
                    get_json_path(entity["state"], path),
                    next_version,
                )
            return await db_call(
                "configure_crdt_policy",
                entity_id=entity_id,
                fields=requested_fields,
                initial_states=initial_states,
                expected_policy_version=current["policy_version"],
                expected_entity_version=entity["version"],
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get(
    "/api/crdt-replicas/{entity_id}",
    dependencies=[Depends(require_scopes("state:read"))],
)
async def list_crdt_replicas(entity_id: str):
    """List tracked CRDT replicas and their retirement/acknowledgment status."""
    if await db_call("get_entity", entity_id) is None:
        raise HTTPException(status_code=404, detail=f"Entity '{entity_id}' not found.")
    return {"entity_id": entity_id, "replicas": await db_call("list_crdt_replicas", entity_id)}


@app.post(
    "/api/crdt-ack/{entity_id}",
    dependencies=[Depends(require_scopes("sync:write"))],
)
async def acknowledge_crdt_context(entity_id: str, request: CrdtAckRequest):
    """Record a replica's observed causal context for safe CRDT compaction."""
    async with lock_entity(entity_id):
        if await db_call("get_entity", entity_id) is None:
            raise HTTPException(status_code=404, detail=f"Entity '{entity_id}' not found.")
        try:
            return await db_call(
                "record_crdt_replica_ack",
                entity_id,
                request.replica_id,
                request.observed_context,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post(
    "/api/crdt-compact/{entity_id}",
    response_model=CrdtCompactResponse,
    dependencies=[Depends(require_scopes("sync:write"))],
)
async def compact_crdt_entity(
    entity_id: str,
    request: Optional[CrdtCompactRequest] = None,
):
    """Retire replicas inactive past the 90-day window and compact stable CRDT metadata."""
    retention_days = request.retention_days if request is not None else 90
    async with lock_entity(entity_id):
        if await db_call("get_entity", entity_id) is None:
            raise HTTPException(status_code=404, detail=f"Entity '{entity_id}' not found.")
        return await db_call("compact_crdt_entity", entity_id, retention_days)


@app.get("/api/audit-logs", dependencies=[Depends(require_scopes("audit:read"))])
async def get_audit_logs(entity_id: Optional[str] = None, limit: int = 50):
    """Retrieve state transition audit logs."""
    return await db_call("list_audit_logs", entity_id=entity_id, limit=limit)


@app.post("/api/reset", dependencies=[Depends(require_scopes("admin:reset"))])
async def reset_database():
    """Reset server database (for testing and demos)."""
    if is_production():
        raise HTTPException(
            status_code=403,
            detail="Database reset is disabled in production.",
        )
    await db_call("clear_all")
    return {"status": "Database cleared"}


@app.post(
    "/api/admin/service-tokens/revoke",
)
async def revoke_service_token(
    request: ServiceTokenRevocationRequest,
    principal: Optional[ServicePrincipal] = Depends(require_scopes("identity:manage")),
):
    target = decode_service_token(request.token)
    if principal is not None and target.site_id != principal.site_id:
        raise HTTPException(
            status_code=403,
            detail="A service token can only revoke tokens from its own site.",
        )
    await db_call(
        "revoke_service_token",
        target.token_id,
        target.expires_at,
    )
    return {"status": "revoked", "token_id": target.token_id}


@app.post(
    "/api/sync",
    response_model=SyncResponse,
)
async def sync_data(
    payload: SyncPayload,
    principal: Optional[ServicePrincipal] = Depends(require_scopes("sync:write")),
):
    if principal is not None and principal.subject != payload.node_id:
        raise HTTPException(
            status_code=403,
            detail="Service token subject does not match the syncing node.",
        )
    return await _process_sync_data(payload)


async def _process_sync_data(payload: SyncPayload):
    verify_sync_payload_signature(payload)
    await enforce_sync_rate_limit(f"node:{payload.node_id}")
    fingerprint = sync_payload_fingerprint(payload)

    async with lock_sync_and_entity(payload.sync_id, payload.entity_id):
        existing_fingerprint = await db_call("get_sync_fingerprint", payload.sync_id)
        if existing_fingerprint and not hmac.compare_digest(
            existing_fingerprint,
            fingerprint,
        ):
            raise HTTPException(
                status_code=409,
                detail="sync_id is already associated with a different payload.",
            )

        await db_call("record_sync_fingerprint", payload.sync_id, fingerprint)
        return await _sync_data(payload)


@app.post(
    "/api/sync/batch",
    response_model=SyncBatchResponse,
    dependencies=[Depends(require_scopes("sync:forward"))],
)
async def sync_batch(request: SyncBatchRequest):
    """Apply a bounded gateway batch in order; each item remains independently idempotent."""
    responses = []
    for payload in request.payloads:
        responses.append(await _process_sync_data(payload))
    return SyncBatchResponse(responses=responses)


async def _sync_data(payload: SyncPayload):
    """
    Main synchronization endpoint.
    1. Detects state divergence / conflict.
    2. Directly applies patch if clean.
    3. Invokes Antigravity Agent if conflict is detected.
    4. Commits authoritative state and returns new baseline to Edge Node.
    """
    cached_response = await db_call("get_sync_result", payload.sync_id)
    if cached_response is not None:
        return SyncResponse.model_validate(cached_response)

    entity_id = payload.entity_id
    current_record = await db_call("get_entity", entity_id)
    crdt_configuration = await db_call("get_crdt_configuration", entity_id)

    # 1. Detect Conflict
    conflict_report = ConflictDetector.evaluate(payload=payload, server_record=current_record)

    if not conflict_report.conflict_detected:
        # Case A: Clean update (no conflict)
        if current_record is None:
            new_state = payload.delta.state_snapshot
            expected_version = None
            resolution_type = "DIRECT_INIT"
            default_notes = "Initial state seed"
        else:
            # Apply delta patch operations to current server state
            new_state = DiffEngine.apply_patch(
                target_state=current_record["state"],
                operations=payload.delta.operations
            )
            # If operations array was empty, fallback to snapshot
            if not payload.delta.operations and payload.delta.state_snapshot:
                new_state = payload.delta.state_snapshot
            expected_version = current_record["version"]
            resolution_type = "DIRECT_COMMIT"
            default_notes = "Clean patch application"

        try:
            new_state, crdt_updates = merge_configured_crdt_fields(
                state=new_state,
                policy_fields=crdt_configuration["fields"],
                stored_states=crdt_configuration["states"],
                incoming_updates=payload.delta.crdt_updates,
                operations=payload.delta.operations,
                node_id=payload.node_id,
                policy_version=crdt_configuration["policy_version"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        if current_record is None and crdt_updates:
            raise HTTPException(
                status_code=409,
                detail="CRDT fields must be configured after entity initialization.",
            )

        if crdt_updates:
            try:
                await db_call(
                    "record_crdt_replica_ack",
                    entity_id,
                    payload.node_id,
                    extract_observed_context(crdt_updates),
                )
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        next_version = expected_version + 1 if expected_version is not None else 1
        response = SyncResponse(
            status="COMMITTED_DIRECT",
            entity_id=entity_id,
            new_version=next_version,
            current_state=new_state,
            conflict_detected=False,
            reconciliation=None
        )
        server_committed = await commit_state_safely(
            entity_id=entity_id,
            expected_version=expected_version,
            new_state=new_state,
            trigger_node_id=payload.node_id,
            was_conflict=False,
            resolution_type=resolution_type,
            notes=payload.delta.intent_summary or default_notes,
            crdt_updates=crdt_updates,
            expected_crdt_policy_version=crdt_configuration["policy_version"],
            sync_id=payload.sync_id,
            sync_response=response.model_dump(mode="json"),
        )
        if response.new_version != server_committed["version"]:
            raise RuntimeError("Persisted sync version did not match the response version.")
        return response

    else:
        # Case B: Divergence detected -> Trigger Antigravity Agent!
        print(f"[SERVER] State conflict detected on '{entity_id}'! Triggering Antigravity Agent...")
        edge_state = payload.delta.state_snapshot
        server_state = current_record["state"] if current_record else {}

        # Reconstruct baseline state before edge went offline
        baseline_state = DiffEngine.reconstruct_baseline(
            edge_state=edge_state,
            operations=payload.delta.operations
        )

        reconciliation_result = await resolve_conflict_with_agent(
            baseline_state=baseline_state,
            server_state=server_state,
            offline_patch=edge_state,
            policy=app.state.reconciliation_policy,
        )

        resolved_state = reconciliation_result.merged_state

        try:
            resolved_state, crdt_updates = merge_configured_crdt_fields(
                state=resolved_state,
                policy_fields=crdt_configuration["fields"],
                stored_states=crdt_configuration["states"],
                incoming_updates=payload.delta.crdt_updates,
                operations=payload.delta.operations,
                node_id=payload.node_id,
                policy_version=crdt_configuration["policy_version"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        reconciliation_result = reconciliation_result.model_copy(
            update={"merged_state": resolved_state}
        )

        if crdt_updates:
            try:
                await db_call(
                    "record_crdt_replica_ack",
                    entity_id,
                    payload.node_id,
                    extract_observed_context(crdt_updates),
                )
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Commit resolved state to global database
        response = SyncResponse(
            status="MERGED_VIA_AGENT",
            entity_id=entity_id,
            new_version=conflict_report.server_version + 1,
            current_state=resolved_state,
            conflict_detected=True,
            reconciliation=reconciliation_result
        )
        server_committed = await commit_state_safely(
            entity_id=entity_id,
            expected_version=conflict_report.server_version,
            new_state=resolved_state,
            trigger_node_id=payload.node_id,
            was_conflict=True,
            resolution_type=reconciliation_result.resolved_by,
            notes=reconciliation_result.resolution_notes,
            crdt_updates=crdt_updates,
            expected_crdt_policy_version=crdt_configuration["policy_version"],
            sync_id=payload.sync_id,
            sync_response=response.model_dump(mode="json"),
        )
        if response.new_version != server_committed["version"]:
            raise RuntimeError("Persisted sync version did not match the response version.")
        return response
