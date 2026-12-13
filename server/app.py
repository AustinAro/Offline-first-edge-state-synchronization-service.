"""
FastAPI Central Server for State Synchronization & Conflict Resolution.
Exposes /api/sync, state queries, audit history, and lifecycle endpoints.
"""

import os
import hashlib
import asyncio
import json
import hmac
from typing import Any, Dict, Optional
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from core.diff_engine import DiffEngine
from core.models import CrdtFieldUpdate, CrdtPolicyUpdate, SyncPayload, SyncResponse
from server.database import GlobalDatabase
from server.conflict_detector import ConflictDetector
from server.agent_reconciler import resolve_conflict_with_agent
from server.crdt_sync import (
    get_json_path,
    merge_configured_crdt_fields,
    seed_crdt_field,
)
from server.auth import (
    is_production,
    require_mutation_auth,
    verify_sync_payload_signature,
)
import logging
import time
from starlette.requests import Request

logger = logging.getLogger("AgenticEdgeServer")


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

# Enable CORS for dashboard interfaces
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global DB instance
db = GlobalDatabase(os.environ.get("SERVER_DB_PATH", "global_state.db"))
sync_processing_lock = asyncio.Lock()


def commit_state_safely(**kwargs):
    try:
        return db.commit_state(**kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.middleware("http")
async def request_logging(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > 1_048_576:
        raise HTTPException(status_code=413, detail="Request payload exceeds 1 MB.")
    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "http_request method=%s path=%s status=%s duration_ms=%.2f",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.get("/api/health")
async def health():
    """Health check endpoint for transport layer pinging."""
    return {"status": "ok", "service": "Agentic State Synchronizer Server"}


@app.get("/api/ready")
async def readiness():
    """Readiness check that verifies persistent storage is reachable."""
    try:
        db.get_entity("__readiness_probe__")
        return {"status": "ready", "service": "Agentic State Synchronizer Server"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Persistence is unavailable.") from exc


@app.get("/api/state/{entity_id}", dependencies=[Depends(require_mutation_auth)])
async def get_entity_state(entity_id: str):
    """Retrieve authoritative entity record."""
    record = db.get_entity(entity_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Entity '{entity_id}' not found.")
    return record


@app.post("/api/state/{entity_id}", dependencies=[Depends(require_mutation_auth)])
async def init_entity_state(entity_id: str, payload: Dict[str, Any]):
    """Initialize or seed an entity state."""
    state = payload.get("state", payload)
    version = payload.get("version", 1)
    try:
        record = db.initialize_entity(entity_id, state, version)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return record


@app.get(
    "/api/crdt-policy/{entity_id}",
    dependencies=[Depends(require_mutation_auth)],
)
async def get_crdt_policy(entity_id: str):
    """Retrieve an entity's CRDT field policy and persisted metadata."""
    if db.get_entity(entity_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Entity '{entity_id}' not found.",
        )
    return db.get_crdt_configuration(entity_id)


@app.put(
    "/api/crdt-policy/{entity_id}",
    dependencies=[Depends(require_mutation_auth)],
)
async def configure_crdt_policy(entity_id: str, request: CrdtPolicyUpdate):
    """Add immutable, explicitly opted-in CRDT field policies."""
    async with sync_processing_lock:
        entity = db.get_entity(entity_id)
        if entity is None:
            raise HTTPException(
                status_code=404,
                detail=f"Entity '{entity_id}' not found.",
            )

        current = db.get_crdt_configuration(entity_id)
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
            return db.configure_crdt_policy(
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


@app.get("/api/audit-logs", dependencies=[Depends(require_mutation_auth)])
async def get_audit_logs(entity_id: Optional[str] = None, limit: int = 50):
    """Retrieve state transition audit logs."""
    return db.list_audit_logs(entity_id=entity_id, limit=limit)


@app.post("/api/reset", dependencies=[Depends(require_mutation_auth)])
async def reset_database():
    """Reset server database (for testing and demos)."""
    if is_production():
        raise HTTPException(
            status_code=403,
            detail="Database reset is disabled in production.",
        )
    db.clear_all()
    return {"status": "Database cleared"}


@app.post(
    "/api/sync",
    response_model=SyncResponse,
    dependencies=[Depends(require_mutation_auth)],
)
async def sync_data(payload: SyncPayload):
    verify_sync_payload_signature(payload)
    canonical_payload_data = payload.model_dump(
        mode="json",
        exclude={
            "timestamp": True,
            "delta": {
                "delta_id": True,
                "created_at": True,
            },
        },
    )
    if payload.delta.crdt_updates is None:
        canonical_payload_data["delta"].pop("crdt_updates", None)
    canonical_payload = json.dumps(
        canonical_payload_data,
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    async with sync_processing_lock:
        existing_fingerprint = db.get_sync_fingerprint(payload.sync_id)
        if existing_fingerprint and not hmac.compare_digest(
            existing_fingerprint,
            fingerprint,
        ):
            raise HTTPException(
                status_code=409,
                detail="sync_id is already associated with a different payload.",
            )

        db.record_sync_fingerprint(payload.sync_id, fingerprint)
        return await _sync_data(payload)

async def _sync_data(payload: SyncPayload):
    """
    Main synchronization endpoint.
    1. Detects state divergence / conflict.
    2. Directly applies patch if clean.
    3. Invokes Antigravity Agent if conflict is detected.
    4. Commits authoritative state and returns new baseline to Edge Node.
    """
    cached_response = db.get_sync_result(payload.sync_id)
    if cached_response is not None:
        return SyncResponse.model_validate(cached_response)

    entity_id = payload.entity_id
    current_record = db.get_entity(entity_id)
    crdt_configuration = db.get_crdt_configuration(entity_id)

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

        server_committed = commit_state_safely(
            entity_id=entity_id,
            expected_version=expected_version,
            new_state=new_state,
            trigger_node_id=payload.node_id,
            was_conflict=False,
            resolution_type=resolution_type,
            notes=payload.delta.intent_summary or default_notes,
            crdt_updates=crdt_updates,
            expected_crdt_policy_version=crdt_configuration["policy_version"],
        )

        response = SyncResponse(
            status="COMMITTED_DIRECT",
            entity_id=entity_id,
            new_version=server_committed["version"],
            current_state=server_committed["state"],
            conflict_detected=False,
            reconciliation=None
        )
        db.record_sync_result(payload.sync_id, response.model_dump())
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
            offline_patch=edge_state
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

        # Commit resolved state to global database
        server_committed = commit_state_safely(
            entity_id=entity_id,
            expected_version=conflict_report.server_version,
            new_state=resolved_state,
            trigger_node_id=payload.node_id,
            was_conflict=True,
            resolution_type=reconciliation_result.resolved_by,
            notes=reconciliation_result.resolution_notes,
            crdt_updates=crdt_updates,
            expected_crdt_policy_version=crdt_configuration["policy_version"],
        )

        response = SyncResponse(
            status="MERGED_VIA_AGENT",
            entity_id=entity_id,
            new_version=server_committed["version"],
            current_state=server_committed["state"],
            conflict_detected=True,
            reconciliation=reconciliation_result
        )
        db.record_sync_result(payload.sync_id, response.model_dump())
        return response
