"""Durable site gateway that batches concurrent device syncs over the WAN."""

import asyncio
import json
import logging
import os
import sqlite3
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, List, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.models import SyncBatchRequest, SyncBatchResponse, SyncPayload, SyncResponse
from core.models import utc_now_iso
from core.idempotency import sync_payload_fingerprint
from server.auth import ServicePrincipal, decode_service_token, require_scopes
from core.secrets import get_secret

logger = logging.getLogger("SiteGateway")


class GatewayOutbox:
    """Persistent copy of work accepted from devices but not yet hub-committed."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS gateway_outbox (
                    sync_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    response_json TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_gateway_outbox_pending
                ON gateway_outbox(status, next_attempt_at, created_at)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS revoked_service_tokens (
                    token_id TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL,
                    revoked_at TEXT NOT NULL
                )
            """)
            conn.execute(
                "DELETE FROM revoked_service_tokens WHERE expires_at < ?",
                (int(datetime.now(timezone.utc).timestamp()),),
            )
            conn.execute("""
                UPDATE gateway_outbox
                SET status = 'PENDING', updated_at = ?
                WHERE status = 'IN_FLIGHT'
            """, (utc_now_iso(),))
            conn.commit()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
        finally:
            conn.close()

    def enqueue(self, payload: SyncPayload) -> Optional[SyncResponse]:
        encoded = json.dumps(
            payload.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        fingerprint = sync_payload_fingerprint(payload)
        with self._lock:
            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT fingerprint, status, response_json FROM gateway_outbox "
                    "WHERE sync_id = ?",
                    (payload.sync_id,),
                ).fetchone()
                if row:
                    if row["fingerprint"] != fingerprint:
                        raise ValueError(
                            "sync_id is already associated with a different payload."
                        )
                    if row["status"] == "COMPLETED" and row["response_json"]:
                        return SyncResponse.model_validate_json(row["response_json"])
                    return None

                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO gateway_outbox (
                        sync_id, fingerprint, payload_json, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'PENDING', ?, ?)
                    """,
                    (payload.sync_id, fingerprint, encoded, now, now),
                )
                conn.commit()
        return None

    def pending(self, limit: int) -> List[sqlite3.Row]:
        now = utc_now_iso()
        with self._lock:
            with self._connection() as conn:
                return conn.execute(
                    """
                    SELECT sync_id, payload_json, created_at
                    FROM gateway_outbox
                    WHERE status = 'PENDING'
                      AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                    ORDER BY created_at, sync_id
                    LIMIT ?
                    """,
                    (now, limit),
                ).fetchall()

    def is_token_revoked(self, token_id: str) -> bool:
        with self._lock:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM revoked_service_tokens WHERE token_id = ?",
                    (token_id,),
                ).fetchone()
                return row is not None

    def revoke_service_token(self, token_id: str, expires_at: int) -> None:
        with self._lock:
            with self._connection() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO revoked_service_tokens (
                        token_id, expires_at, revoked_at
                    ) VALUES (?, ?, ?)
                    """,
                    (token_id, expires_at, utc_now_iso()),
                )
                conn.commit()

    def mark_in_flight(self, sync_ids: List[str]) -> None:
        with self._lock:
            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    """
                    UPDATE gateway_outbox SET status = 'IN_FLIGHT', updated_at = ?
                    WHERE sync_id = ? AND status = 'PENDING'
                    """,
                    [(utc_now_iso(), sync_id) for sync_id in sync_ids],
                )
                conn.commit()

    def mark_completed(self, responses: Dict[str, SyncResponse]) -> None:
        with self._lock:
            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for sync_id, response in responses.items():
                    cursor = conn.execute(
                        """
                        UPDATE gateway_outbox
                        SET status = 'COMPLETED', response_json = ?,
                            last_error = NULL, next_attempt_at = NULL,
                            updated_at = ?
                        WHERE sync_id = ?
                        """,
                        (response.model_dump_json(), utc_now_iso(), sync_id),
                    )
                    if cursor.rowcount != 1:
                        raise KeyError(f"Gateway outbox item '{sync_id}' disappeared")
                conn.commit()

    def requeue(self, sync_ids: List[str], error: str) -> None:
        with self._lock:
            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for sync_id in sync_ids:
                    row = conn.execute(
                        "SELECT attempts FROM gateway_outbox WHERE sync_id = ?",
                        (sync_id,),
                    ).fetchone()
                    if row is None:
                        continue
                    attempts = row["attempts"] + 1
                    delay = min(60, 2 ** min(attempts, 6))
                    next_attempt = (
                        datetime.now(timezone.utc) + timedelta(seconds=delay)
                    ).isoformat()
                    conn.execute(
                        """
                        UPDATE gateway_outbox
                        SET status = 'PENDING', attempts = ?, next_attempt_at = ?,
                            last_error = ?, updated_at = ?
                        WHERE sync_id = ?
                        """,
                        (attempts, next_attempt, error[:1000], utc_now_iso(), sync_id),
                    )
                conn.commit()

    def get_response(self, sync_id: str) -> Optional[SyncResponse]:
        with self._lock:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT status, response_json FROM gateway_outbox WHERE sync_id = ?",
                    (sync_id,),
                ).fetchone()
        if row and row["status"] == "COMPLETED" and row["response_json"]:
            return SyncResponse.model_validate_json(row["response_json"])
        return None

    def pending_count(self) -> int:
        with self._lock:
            with self._connection() as conn:
                return conn.execute(
                    "SELECT COUNT(*) FROM gateway_outbox WHERE status != 'COMPLETED'"
                ).fetchone()[0]


class SiteGateway:
    def __init__(
        self,
        outbox: GatewayOutbox,
        central_url: str,
        batch_size: int = 10,
        max_wait_seconds: float = 0.15,
        response_timeout: float = 3.5,
        upstream_client: Optional[httpx.AsyncClient] = None,
    ):
        if not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be between 1 and 100")
        if max_wait_seconds <= 0 or response_timeout <= 0:
            raise ValueError("Gateway timeouts must be positive")
        self.outbox = outbox
        self.central_url = central_url.rstrip("/")
        self.batch_size = batch_size
        self.max_wait_seconds = max_wait_seconds
        self.response_timeout = response_timeout
        self.upstream_client = upstream_client
        self._owns_client = upstream_client is None
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._waiters: Dict[str, asyncio.Event] = {}
        self._task: Optional[asyncio.Task] = None

    async def stage(self, payload: SyncPayload) -> None:
        try:
            self.outbox.enqueue(payload)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        self._wake.set()

    async def start(self) -> None:
        if self.upstream_client is None:
            timeout = float(os.environ.get("GATEWAY_UPSTREAM_TIMEOUT", "5"))
            headers = {}
            token = get_secret(
                "CENTRAL_SYNC_API_TOKEN",
                get_secret("SYNC_API_TOKEN"),
            )
            if token:
                headers["Authorization"] = f"Bearer {token}"
            self.upstream_client = httpx.AsyncClient(
                timeout=timeout,
                headers=headers,
            )
        self._task = asyncio.create_task(self._run(), name="site-gateway-batcher")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task:
            await self._task
        if self._owns_client and self.upstream_client:
            await self.upstream_client.aclose()

    async def submit(self, payload: SyncPayload) -> SyncResponse:
        await self.stage(payload)
        cached = self.outbox.get_response(payload.sync_id)
        if cached is not None:
            return cached

        waiter = self._waiters.setdefault(payload.sync_id, asyncio.Event())
        try:
            await asyncio.wait_for(waiter.wait(), timeout=self.response_timeout)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=503,
                detail="Sync is durably queued at the site gateway and will be retried.",
                headers={"Retry-After": "2"},
            ) from exc

        response = self.outbox.get_response(payload.sync_id)
        if response is None:
            raise HTTPException(
                status_code=503,
                detail="Gateway forwarding completed without a durable response.",
            )
        return response

    async def submit_batch(self, payloads: List[SyncPayload]) -> List[SyncResponse]:
        responses: Dict[str, SyncResponse] = {}
        waiting: Dict[str, asyncio.Event] = {}
        for payload in payloads:
            try:
                cached = self.outbox.enqueue(payload)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if cached is not None:
                responses[payload.sync_id] = cached
            else:
                waiting[payload.sync_id] = self._waiters.setdefault(
                    payload.sync_id,
                    asyncio.Event(),
                )
        self._wake.set()
        try:
            if waiting:
                await asyncio.wait_for(
                    asyncio.gather(*(event.wait() for event in waiting.values())),
                    timeout=self.response_timeout,
                )
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=503,
                detail="Sync batch is durably queued at the site gateway and will be retried.",
                headers={"Retry-After": "2"},
            ) from exc

        for sync_id in waiting:
            response = self.outbox.get_response(sync_id)
            if response is None:
                raise HTTPException(
                    status_code=503,
                    detail="Gateway forwarding completed without a durable response.",
                )
            responses[sync_id] = response
        return [responses[payload.sync_id] for payload in payloads]

    async def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            rows = self.outbox.pending(self.batch_size)
            if rows:
                oldest = datetime.fromisoformat(rows[0]["created_at"])
                age = max(
                    0.0,
                    (datetime.now(timezone.utc) - oldest).total_seconds(),
                )
                if len(rows) >= self.batch_size or age >= self.max_wait_seconds:
                    await self._forward(rows)
                    continue
                wait_seconds = min(self.max_wait_seconds - age, 0.25)
            else:
                wait_seconds = 0.25

            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                pass

    async def _forward(self, rows: List[sqlite3.Row]) -> None:
        sync_ids = [row["sync_id"] for row in rows]
        payloads = [
            SyncPayload.model_validate_json(row["payload_json"])
            for row in rows
        ]
        self.outbox.mark_in_flight(sync_ids)
        try:
            if self.upstream_client is None:
                raise RuntimeError("Gateway upstream client has not started")
            response = await self.upstream_client.post(
                f"{self.central_url}/api/sync/batch",
                json=SyncBatchRequest(payloads=payloads).model_dump(mode="json"),
            )
            response.raise_for_status()
            batch = SyncBatchResponse.model_validate(response.json())
            if len(batch.responses) != len(payloads):
                raise ValueError("Central hub returned an incomplete batch response")
            response_map = {}
            for payload, item_response in zip(payloads, batch.responses):
                if item_response.entity_id != payload.entity_id:
                    raise ValueError("Central hub returned a mismatched batch response")
                response_map[payload.sync_id] = item_response
            self.outbox.mark_completed(response_map)
            for sync_id in sync_ids:
                waiter = self._waiters.pop(sync_id, None)
                if waiter:
                    waiter.set()
        except Exception as exc:
            logger.warning(
                "gateway_batch_forward_failed site=%s count=%d error=%s",
                os.environ.get("SITE_ID", "unspecified"),
                len(sync_ids),
                exc,
            )
            self.outbox.requeue(sync_ids, str(exc))
            for sync_id in sync_ids:
                waiter = self._waiters.pop(sync_id, None)
                if waiter:
                    waiter.set()
            await asyncio.sleep(0.05)


def create_app(
    outbox_path: Optional[str] = None,
    central_url: Optional[str] = None,
    batch_size: Optional[int] = None,
    max_wait_seconds: Optional[float] = None,
    response_timeout: Optional[float] = None,
    upstream_client: Optional[httpx.AsyncClient] = None,
) -> FastAPI:
    outbox = GatewayOutbox(
        outbox_path or os.environ.get("GATEWAY_DB_PATH", "site_gateway.db")
    )
    gateway = SiteGateway(
        outbox=outbox,
        central_url=central_url or os.environ.get(
            "SYNC_CENTRAL_URL",
            "http://127.0.0.1:8000",
        ),
        batch_size=(
            batch_size
            if batch_size is not None
            else int(os.environ.get("GATEWAY_BATCH_SIZE", "10"))
        ),
        max_wait_seconds=(
            max_wait_seconds
            if max_wait_seconds is not None
            else int(os.environ.get("GATEWAY_MAX_BATCH_WAIT_MS", "150")) / 1000
        ),
        response_timeout=(
            response_timeout
            if response_timeout is not None
            else float(os.environ.get("GATEWAY_RESPONSE_TIMEOUT", "3.5"))
        ),
        upstream_client=upstream_client,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await gateway.start()
        yield
        await gateway.stop()

    app = FastAPI(
        title="Agentic Edge Site Gateway",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.gateway = gateway
    app.state.db = outbox

    def require_node_subject(
        payload: SyncPayload,
        principal: Optional[ServicePrincipal],
    ) -> None:
        if principal is not None and principal.subject != payload.node_id:
            raise HTTPException(
                status_code=403,
                detail="Service token subject does not match the syncing node.",
            )

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "service": "Agentic Edge Site Gateway"}

    @app.get("/api/ready")
    async def readiness():
        try:
            outbox.pending_count()
            return {"status": "ready", "service": "Agentic Edge Site Gateway"}
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503,
                detail="Gateway persistence is unavailable.",
            ) from exc

    @app.get("/api/state/{entity_id}")
    async def get_state(
        entity_id: str,
        _: None = Depends(require_scopes("state:read")),
    ):
        if gateway.upstream_client is None:
            raise HTTPException(status_code=503, detail="Gateway is not ready.")
        try:
            response = await gateway.upstream_client.get(
                f"{gateway.central_url}/api/state/{entity_id}"
            )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=503,
                detail="Central hub is unavailable.",
            ) from exc
        try:
            content = response.json()
        except ValueError:
            content = {"detail": "Central hub returned an invalid response."}
        return JSONResponse(status_code=response.status_code, content=content)

    @app.post("/api/sync", response_model=SyncResponse)
    async def enqueue_sync(
        payload: SyncPayload,
        principal: Optional[ServicePrincipal] = Depends(
            require_scopes("sync:write")
        ),
    ):
        require_node_subject(payload, principal)
        return await gateway.submit(payload)

    @app.post("/api/replicate")
    async def replicate_payload(
        payload: SyncPayload,
        principal: Optional[ServicePrincipal] = Depends(
            require_scopes("sync:replicate")
        ),
    ):
        require_node_subject(payload, principal)
        await gateway.stage(payload)
        return {
            "sync_id": payload.sync_id,
            "durable": True,
            "site_id": os.environ.get("SITE_ID", "unspecified"),
        }

    @app.post("/api/sync/batch", response_model=SyncBatchResponse)
    async def enqueue_batch(
        request: SyncBatchRequest,
        _: None = Depends(require_scopes("sync:write")),
    ):
        responses = await gateway.submit_batch(request.payloads)
        return SyncBatchResponse(responses=responses)

    class ServiceTokenRevocationRequest(BaseModel):
        token: str

    @app.post("/api/admin/service-tokens/revoke")
    async def revoke_service_token(
        request: ServiceTokenRevocationRequest,
        principal: Optional[ServicePrincipal] = Depends(
            require_scopes("identity:manage")
        ),
    ):
        target = decode_service_token(request.token)
        if principal is not None and target.site_id != principal.site_id:
            raise HTTPException(
                status_code=403,
                detail="A service token can only revoke tokens from its own site.",
            )
        outbox.revoke_service_token(target.token_id, target.expires_at)
        return {"status": "revoked", "token_id": target.token_id}

    return app


app = create_app()
