"""Async PostgreSQL persistence for horizontally scalable hub deployments."""

import hashlib
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from core.models import (
    AuditLogEntry,
    CrdtFieldUpdate,
    MultiValueRegisterState,
    ReplicatedListState,
    utc_now_iso,
)
from core.secrets import get_secret
from server.database import (
    AUDIT_CHAIN_GENESIS_HASH,
    AUDIT_CHAIN_HASH_VERSION,
    CRDT_STATE_FORMAT_VERSION,
    GlobalDatabase,
)


class PostgresDatabase:
    """PostgreSQL JSONB storage with row/advisory locks across API processes."""

    def __init__(self):
        self.pool = None
        self.lock_pool = None

    async def start(self) -> None:
        try:
            import asyncpg
        except ImportError as exc:
            raise RuntimeError(
                "asyncpg is required when PostgreSQL persistence is configured."
            ) from exc

        password = get_secret("PG_PASSWORD")
        dsn = get_secret("DATABASE_URL")
        if not dsn and not password:
            raise RuntimeError(
                "Configure DATABASE_URL or PG_PASSWORD/PG_PASSWORD_FILE."
            )
        options = {
            "min_size": int(os.environ.get("PG_POOL_MIN_SIZE", "2")),
            "max_size": int(os.environ.get("PG_POOL_MAX_SIZE", "10")),
            "command_timeout": float(os.environ.get("PG_COMMAND_TIMEOUT", "10")),
            "server_settings": {"application_name": "agentic-edge-sync"},
        }
        if dsn:
            self.pool = await asyncpg.create_pool(dsn=dsn, **options)
            connection_options = {
                "dsn": dsn,
                "server_settings": options["server_settings"],
            }
        else:
            connection_options = {
                "host": os.environ.get("PGHOST", "postgres"),
                "port": int(os.environ.get("PGPORT", "5432")),
                "database": os.environ.get("PGDATABASE", "edge_sync"),
                "user": os.environ.get("PGUSER", "edge_sync"),
                "password": password,
                "server_settings": options["server_settings"],
            }
            self.lock_connection_options = connection_options
            self.pool = await asyncpg.create_pool(
                **connection_options,
                min_size=options["min_size"],
                max_size=options["max_size"],
                command_timeout=options["command_timeout"],
            )
        self.lock_pool = await asyncpg.create_pool(
            **connection_options,
            min_size=1,
            max_size=int(os.environ.get("PG_LOCK_POOL_MAX_SIZE", "5")),
            command_timeout=options["command_timeout"],
        )
        await self._initialize_schema()

    async def close(self) -> None:
        if self.lock_pool is not None:
            await self.lock_pool.close()
            self.lock_pool = None
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def _initialize_schema(self) -> None:
        if self.pool is None:
            raise RuntimeError("PostgreSQL pool has not started.")
        async with self.pool.acquire() as conn:
            await conn.execute(f"""
                CREATE TABLE IF NOT EXISTS entities (
                    entity_id TEXT PRIMARY KEY,
                    version BIGINT NOT NULL DEFAULT 1,
                    state_json JSONB NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    audit_head_hash TEXT NOT NULL DEFAULT '{AUDIT_CHAIN_GENESIS_HASH}',
                    audit_head_version INTEGER NOT NULL DEFAULT {AUDIT_CHAIN_HASH_VERSION}
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    log_id TEXT PRIMARY KEY,
                    entity_id TEXT NOT NULL,
                    from_version BIGINT NOT NULL,
                    to_version BIGINT NOT NULL,
                    trigger_node_id TEXT NOT NULL,
                    was_conflict BOOLEAN NOT NULL,
                    resolution_type TEXT NOT NULL,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    chain_hash TEXT NOT NULL,
                    hash_version INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_entity_created
                    ON audit_logs(entity_id, created_at);
                CREATE TABLE IF NOT EXISTS sync_results (
                    sync_id TEXT PRIMARY KEY,
                    response_json JSONB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_fingerprints (
                    sync_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS crdt_policies (
                    entity_id TEXT PRIMARY KEY,
                    policy_version INTEGER NOT NULL,
                    fields_json JSONB NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS crdt_states (
                    entity_id TEXT NOT NULL,
                    field_path TEXT NOT NULL,
                    crdt_kind TEXT NOT NULL,
                    format_version INTEGER NOT NULL,
                    state_json JSONB NOT NULL,
                    PRIMARY KEY (entity_id, field_path)
                );
                CREATE TABLE IF NOT EXISTS crdt_replicas (
                    entity_id TEXT NOT NULL,
                    replica_id TEXT NOT NULL,
                    acked_context_json JSONB NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    retired_at TEXT,
                    PRIMARY KEY (entity_id, replica_id)
                );
                CREATE TABLE IF NOT EXISTS revoked_service_tokens (
                    token_id TEXT PRIMARY KEY,
                    expires_at BIGINT NOT NULL,
                    revoked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS api_rate_limits (
                    bucket_key TEXT PRIMARY KEY,
                    window_start BIGINT NOT NULL,
                    request_count BIGINT NOT NULL
                );
            """)
            await conn.execute(
                "DELETE FROM revoked_service_tokens WHERE expires_at < $1",
                int(time.time()),
            )

    def _require_pool(self):
        if self.pool is None:
            raise RuntimeError("PostgreSQL database is not ready.")
        return self.pool

    @staticmethod
    def _lock_key(namespace: str, value: str) -> int:
        digest = hashlib.blake2b(
            f"{namespace}:{value}".encode("utf-8"),
            digest_size=8,
        ).digest()
        return int.from_bytes(digest, byteorder="big", signed=True)

    @asynccontextmanager
    async def lock_sync_and_entity(self, sync_id: str, entity_id: str):
        self._require_pool()
        if self.lock_pool is None:
            raise RuntimeError("PostgreSQL advisory lock pool has not started.")
        keys = sorted({
            self._lock_key("sync", sync_id),
            self._lock_key("entity", entity_id),
        })
        async with self.lock_pool.acquire() as conn:
            acquired = []
            try:
                for key in keys:
                    await conn.execute("SELECT pg_advisory_lock($1)", key)
                    acquired.append(key)
                yield
            finally:
                for key in reversed(acquired):
                    await conn.execute("SELECT pg_advisory_unlock($1)", key)

    @asynccontextmanager
    async def lock_entity(self, entity_id: str):
        self._require_pool()
        if self.lock_pool is None:
            raise RuntimeError("PostgreSQL advisory lock pool has not started.")
        key = self._lock_key("entity", entity_id)
        async with self.lock_pool.acquire() as conn:
            await conn.execute("SELECT pg_advisory_lock($1)", key)
            try:
                yield
            finally:
                await conn.execute("SELECT pg_advisory_unlock($1)", key)

    async def get_entity(self, entity_id: str) -> Optional[Dict[str, Any]]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT entity_id, version, state_json::text AS state_json, updated_at
                FROM entities WHERE entity_id = $1
                """,
                entity_id,
            )
        if row is None:
            return None
        return {
            "entity_id": row["entity_id"],
            "version": row["version"],
            "state": json.loads(row["state_json"]),
            "updated_at": row["updated_at"],
        }

    async def get_crdt_configuration(self, entity_id: str) -> Dict[str, Any]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            policy = await conn.fetchrow(
                """
                SELECT policy_version, fields_json::text AS fields_json
                FROM crdt_policies WHERE entity_id = $1
                """,
                entity_id,
            )
            if policy is None:
                return {
                    "entity_id": entity_id,
                    "policy_version": 0,
                    "fields": {},
                    "states": {},
                }

            fields = json.loads(policy["fields_json"])
            rows = await conn.fetch(
                """
                SELECT field_path, crdt_kind, format_version,
                       state_json::text AS state_json
                FROM crdt_states WHERE entity_id = $1 ORDER BY field_path
                """,
                entity_id,
            )

        states: Dict[str, CrdtFieldUpdate] = {}
        for row in rows:
            if row["format_version"] != CRDT_STATE_FORMAT_VERSION:
                raise ValueError(
                    f"Unsupported CRDT metadata format for field '{row['field_path']}'"
                )
            data = json.loads(row["state_json"])
            if row["crdt_kind"] == "ordered_list":
                crdt_state = ReplicatedListState.model_validate(data)
            elif row["crdt_kind"] == "multi_value_register":
                crdt_state = MultiValueRegisterState.model_validate(data)
            else:
                raise ValueError(f"Unsupported CRDT type for field '{row['field_path']}'")
            states[row["field_path"]] = CrdtFieldUpdate(
                policy_version=policy["policy_version"],
                kind=row["crdt_kind"],
                state=crdt_state,
            )
        if set(states) != set(fields) or any(
            states[path].kind != kind for path, kind in fields.items()
        ):
            raise ValueError("Persisted CRDT states do not match the field policy")
        return {
            "entity_id": entity_id,
            "policy_version": policy["policy_version"],
            "fields": fields,
            "states": states,
        }

    async def get_sync_result(self, sync_id: str) -> Optional[Dict[str, Any]]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT response_json::text FROM sync_results WHERE sync_id = $1",
                sync_id,
            )
        return json.loads(value) if value is not None else None

    async def get_sync_fingerprint(self, sync_id: str) -> Optional[str]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT fingerprint FROM sync_fingerprints WHERE sync_id = $1",
                sync_id,
            )

    async def record_sync_fingerprint(self, sync_id: str, fingerprint: str) -> None:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO sync_fingerprints(sync_id, fingerprint, created_at)
                VALUES ($1, $2, $3)
                ON CONFLICT (sync_id) DO NOTHING
                """,
                sync_id,
                fingerprint,
                utc_now_iso(),
            )

    async def record_sync_result(
        self,
        sync_id: str,
        response: Dict[str, Any],
    ) -> None:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO sync_results(sync_id, response_json, created_at)
                VALUES ($1, $2::jsonb, $3)
                ON CONFLICT (sync_id) DO NOTHING
                """,
                sync_id,
                json.dumps(response, separators=(",", ":"), allow_nan=False),
                utc_now_iso(),
            )

    async def initialize_entity(
        self,
        entity_id: str,
        initial_state: Dict[str, Any],
        initial_version: int = 1,
    ) -> Dict[str, Any]:
        pool = self._require_pool()
        now = utc_now_iso()
        async with pool.acquire() as conn:
            async with conn.transaction():
                policy = await conn.fetchval(
                    "SELECT 1 FROM crdt_policies WHERE entity_id = $1",
                    entity_id,
                )
                if policy:
                    raise ValueError(
                        "An entity with CRDT field policies cannot be reinitialized"
                    )
                await conn.execute(
                    """
                    INSERT INTO entities (
                        entity_id, version, state_json, created_at, updated_at,
                        audit_head_hash, audit_head_version
                    ) VALUES ($1, $2, $3::jsonb, $4, $4, $5, $6)
                    ON CONFLICT (entity_id) DO UPDATE SET
                        version = EXCLUDED.version,
                        state_json = EXCLUDED.state_json,
                        updated_at = EXCLUDED.updated_at
                    """,
                    entity_id,
                    initial_version,
                    json.dumps(initial_state, allow_nan=False),
                    now,
                    AUDIT_CHAIN_GENESIS_HASH,
                    AUDIT_CHAIN_HASH_VERSION,
                )
        return {
            "entity_id": entity_id,
            "version": initial_version,
            "state": initial_state,
            "updated_at": now,
        }

    async def configure_crdt_policy(
        self,
        entity_id: str,
        fields: Dict[str, str],
        initial_states: Dict[str, CrdtFieldUpdate],
        expected_policy_version: int,
        expected_entity_version: int,
    ) -> Dict[str, Any]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                entity = await conn.fetchrow(
                    "SELECT version FROM entities WHERE entity_id = $1 FOR UPDATE",
                    entity_id,
                )
                if entity is None:
                    raise KeyError(f"Entity '{entity_id}' does not exist")
                if entity["version"] != expected_entity_version:
                    raise ValueError("Entity state changed; reload it and retry")
                policy = await conn.fetchrow(
                    """
                    SELECT policy_version, fields_json::text AS fields_json
                    FROM crdt_policies WHERE entity_id = $1 FOR UPDATE
                    """,
                    entity_id,
                )
                current_version = policy["policy_version"] if policy else 0
                current_fields = json.loads(policy["fields_json"]) if policy else {}
                if current_version != expected_policy_version:
                    raise ValueError("CRDT policy changed; reload it and retry")
                if any(fields.get(path) != kind for path, kind in current_fields.items()):
                    raise ValueError(
                        "Existing CRDT field policies cannot be removed or changed"
                    )
                new_paths = set(fields) - set(current_fields)
                if set(initial_states) != new_paths:
                    raise ValueError(
                        "Initial CRDT state must be supplied for each newly configured field"
                    )
                next_version = current_version + 1 if new_paths else current_version
                for path in new_paths:
                    update = initial_states[path]
                    if update.kind != fields[path] or update.policy_version != next_version:
                        raise ValueError(
                            f"Initial CRDT state for '{path}' does not match the policy"
                        )
                if new_paths:
                    await conn.execute(
                        """
                        INSERT INTO crdt_policies (
                            entity_id, policy_version, fields_json, updated_at
                        ) VALUES ($1, $2, $3::jsonb, $4)
                        ON CONFLICT (entity_id) DO UPDATE SET
                            policy_version = EXCLUDED.policy_version,
                            fields_json = EXCLUDED.fields_json,
                            updated_at = EXCLUDED.updated_at
                        """,
                        entity_id,
                        next_version,
                        json.dumps(fields, sort_keys=True),
                        utc_now_iso(),
                    )
                    await self._upsert_crdt_states(conn, entity_id, initial_states)
        return await self.get_crdt_configuration(entity_id)

    @staticmethod
    async def _upsert_crdt_states(conn, entity_id: str, states: Dict[str, CrdtFieldUpdate]):
        for path, update in states.items():
            state_json = json.dumps(
                update.state.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            await conn.execute(
                """
                INSERT INTO crdt_states (
                    entity_id, field_path, crdt_kind, format_version, state_json
                ) VALUES ($1, $2, $3, $4, $5::jsonb)
                ON CONFLICT (entity_id, field_path) DO UPDATE SET
                    crdt_kind = EXCLUDED.crdt_kind,
                    format_version = EXCLUDED.format_version,
                    state_json = EXCLUDED.state_json
                """,
                entity_id,
                path,
                update.kind,
                CRDT_STATE_FORMAT_VERSION,
                state_json,
            )

    async def commit_state(
        self,
        entity_id: str,
        expected_version: Optional[int],
        new_state: Dict[str, Any],
        trigger_node_id: str,
        was_conflict: bool,
        resolution_type: str,
        notes: Optional[str] = None,
        crdt_updates: Optional[Dict[str, CrdtFieldUpdate]] = None,
        expected_crdt_policy_version: Optional[int] = None,
        sync_id: Optional[str] = None,
        sync_response: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT version, audit_head_hash, audit_head_version
                    FROM entities WHERE entity_id = $1 FOR UPDATE
                    """,
                    entity_id,
                )
                current_version = row["version"] if row else 0
                previous_hash = (
                    row["audit_head_hash"]
                    if row and row["audit_head_version"] == AUDIT_CHAIN_HASH_VERSION
                    else AUDIT_CHAIN_GENESIS_HASH
                )
                if expected_version is not None and expected_version != current_version:
                    raise ValueError(
                        f"Concurrency error: expected version {expected_version} "
                        f"but server is at {current_version}"
                    )

                policy = None
                if crdt_updates or expected_crdt_policy_version is not None:
                    policy = await conn.fetchrow(
                        """
                        SELECT policy_version, fields_json::text AS fields_json
                        FROM crdt_policies WHERE entity_id = $1 FOR UPDATE
                        """,
                        entity_id,
                    )
                actual_policy_version = policy["policy_version"] if policy else 0
                if (
                    expected_crdt_policy_version is not None
                    and actual_policy_version != expected_crdt_policy_version
                ):
                    raise ValueError("CRDT policy changed; reload it and retry")
                if crdt_updates:
                    if policy is None:
                        raise ValueError("CRDT updates require a configured field policy")
                    fields = json.loads(policy["fields_json"])
                    for path, update in crdt_updates.items():
                        if fields.get(path) != update.kind:
                            raise ValueError(
                                f"CRDT update for '{path}' does not match its policy"
                            )
                        if update.policy_version != policy["policy_version"]:
                            raise ValueError("CRDT policy changed; reload it and retry")

                next_version = current_version + 1
                now = utc_now_iso()
                await conn.execute(
                    """
                    INSERT INTO entities (
                        entity_id, version, state_json, created_at, updated_at,
                        audit_head_hash, audit_head_version
                    ) VALUES ($1, $2, $3::jsonb, $4, $4, $5, $6)
                    ON CONFLICT (entity_id) DO UPDATE SET
                        version = EXCLUDED.version,
                        state_json = EXCLUDED.state_json,
                        updated_at = EXCLUDED.updated_at
                    """,
                    entity_id,
                    next_version,
                    json.dumps(new_state, allow_nan=False),
                    now,
                    AUDIT_CHAIN_GENESIS_HASH,
                    AUDIT_CHAIN_HASH_VERSION,
                )
                audit = AuditLogEntry(
                    entity_id=entity_id,
                    from_version=current_version,
                    to_version=next_version,
                    trigger_node_id=trigger_node_id,
                    was_conflict=was_conflict,
                    resolution_type=resolution_type,
                    notes=notes,
                )
                audit_data = audit.model_dump(mode="json")
                chain_hash = GlobalDatabase._audit_chain_hash(audit_data, previous_hash)
                await conn.execute(
                    """
                    INSERT INTO audit_logs (
                        log_id, entity_id, from_version, to_version,
                        trigger_node_id, was_conflict, resolution_type, notes,
                        created_at, previous_hash, chain_hash, hash_version
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                    """,
                    audit.log_id,
                    audit.entity_id,
                    audit.from_version,
                    audit.to_version,
                    audit.trigger_node_id,
                    audit.was_conflict,
                    audit.resolution_type,
                    audit.notes,
                    audit.created_at,
                    previous_hash,
                    chain_hash,
                    AUDIT_CHAIN_HASH_VERSION,
                )
                await conn.execute(
                    """
                    UPDATE entities SET audit_head_hash = $1, audit_head_version = $2
                    WHERE entity_id = $3
                    """,
                    chain_hash,
                    AUDIT_CHAIN_HASH_VERSION,
                    entity_id,
                )
                if crdt_updates:
                    await self._upsert_crdt_states(conn, entity_id, crdt_updates)
                if sync_id and sync_response:
                    await conn.execute(
                        """
                        INSERT INTO sync_results(sync_id, response_json, created_at)
                        VALUES ($1, $2::jsonb, $3)
                        ON CONFLICT (sync_id) DO NOTHING
                        """,
                        sync_id,
                        json.dumps(sync_response, separators=(",", ":"), allow_nan=False),
                        now,
                    )
        return {
            "entity_id": entity_id,
            "version": next_version,
            "state": new_state,
            "updated_at": now,
        }

    async def list_audit_logs(
        self,
        entity_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            if entity_id is None:
                rows = await conn.fetch(
                    "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT $1",
                    limit,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM audit_logs WHERE entity_id = $1
                    ORDER BY created_at DESC LIMIT $2
                    """,
                    entity_id,
                    limit,
                )
        return [dict(row) for row in rows]

    async def is_token_revoked(self, token_id: str) -> bool:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM revoked_service_tokens WHERE token_id = $1)",
                token_id,
            )

    async def revoke_service_token(self, token_id: str, expires_at: int) -> None:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO revoked_service_tokens(token_id, expires_at, revoked_at)
                VALUES ($1, $2, $3) ON CONFLICT (token_id) DO NOTHING
                """,
                token_id,
                expires_at,
                utc_now_iso(),
            )

    async def consume_rate_limit(
        self,
        bucket_key: str,
        limit: int,
        window_seconds: int,
    ) -> bool:
        if limit < 1 or window_seconds < 1:
            raise ValueError("Rate-limit values must be positive.")
        pool = self._require_pool()
        now = int(time.time())
        window_start = now - (now % window_seconds)
        async with pool.acquire() as conn:
            count = await conn.fetchval(
                """
                INSERT INTO api_rate_limits(bucket_key, window_start, request_count)
                VALUES ($1, $2, 1)
                ON CONFLICT (bucket_key) DO UPDATE SET
                    request_count = CASE
                        WHEN api_rate_limits.window_start = EXCLUDED.window_start
                        THEN api_rate_limits.request_count + 1
                        ELSE 1
                    END,
                    window_start = EXCLUDED.window_start
                RETURNING request_count
                """,
                bucket_key,
                window_start,
            )
        return count <= limit

    async def clear_all(self) -> None:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                TRUNCATE TABLE crdt_replicas, crdt_states, crdt_policies, sync_fingerprints,
                    sync_results, audit_logs, entities, revoked_service_tokens
                """
            )

    async def record_crdt_replica_ack(
        self,
        entity_id: str,
        replica_id: str,
        observed_context: Dict[str, int],
        last_seen_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record or update a replica's acknowledged CRDT context, rejecting retired replicas."""
        from core.retention import CRDT_REPLICA_RETENTION_DAYS, is_replica_expired

        pool = self._require_pool()
        now_iso = last_seen_at or utc_now_iso()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT acked_context_json, last_seen_at, retired_at
                    FROM crdt_replicas
                    WHERE entity_id = $1 AND replica_id = $2
                    FOR UPDATE
                    """,
                    entity_id,
                    replica_id,
                )
                if row is not None:
                    if row["retired_at"] is not None or is_replica_expired(
                        row["last_seen_at"],
                        retention_days=CRDT_REPLICA_RETENTION_DAYS,
                    ):
                        if row["retired_at"] is None:
                            await conn.execute(
                                """
                                UPDATE crdt_replicas
                                SET retired_at = $1
                                WHERE entity_id = $2 AND replica_id = $3
                                """,
                                now_iso,
                                entity_id,
                                replica_id,
                            )
                        raise ValueError(
                            f"Replica '{replica_id}' is retired after exceeding the "
                            f"{CRDT_REPLICA_RETENTION_DAYS}-day offline retention window."
                        )
                    existing_ctx = self._decode_json(row["acked_context_json"])
                else:
                    existing_ctx = {}

                merged_ctx = dict(existing_ctx)
                for key, counter in observed_context.items():
                    merged_ctx[key] = max(int(merged_ctx.get(key, 0)), int(counter))

                await conn.execute(
                    """
                    INSERT INTO crdt_replicas (
                        entity_id, replica_id, acked_context_json, last_seen_at, retired_at
                    ) VALUES ($1, $2, $3::jsonb, $4, NULL)
                    ON CONFLICT (entity_id, replica_id) DO UPDATE SET
                        acked_context_json = EXCLUDED.acked_context_json,
                        last_seen_at = EXCLUDED.last_seen_at
                    """,
                    entity_id,
                    replica_id,
                    json.dumps(merged_ctx, sort_keys=True),
                    now_iso,
                )
        return {
            "entity_id": entity_id,
            "replica_id": replica_id,
            "acked_context": merged_ctx,
            "last_seen_at": now_iso,
            "retired_at": None,
        }

    async def list_crdt_replicas(self, entity_id: str) -> List[Dict[str, Any]]:
        pool = self._require_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT entity_id, replica_id, acked_context_json, last_seen_at, retired_at
                FROM crdt_replicas
                WHERE entity_id = $1
                ORDER BY replica_id
                """,
                entity_id,
            )
            return [
                {
                    "entity_id": row["entity_id"],
                    "replica_id": row["replica_id"],
                    "acked_context": self._decode_json(row["acked_context_json"]),
                    "last_seen_at": row["last_seen_at"],
                    "retired_at": row["retired_at"],
                }
                for row in rows
            ]

    async def compact_crdt_entity(
        self,
        entity_id: str,
        retention_days: int = 90,
        now=None,
    ) -> Dict[str, Any]:
        from server.crdt_sync import compute_compaction_plan

        pool = self._require_pool()
        now_iso = now.isoformat() if now is not None else utc_now_iso()
        config = await self.get_crdt_configuration(entity_id)
        async with pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    """
                    SELECT replica_id, acked_context_json, last_seen_at, retired_at
                    FROM crdt_replicas
                    WHERE entity_id = $1
                    ORDER BY replica_id
                    FOR UPDATE
                    """,
                    entity_id,
                )
                replicas = [
                    {
                        "replica_id": row["replica_id"],
                        "acked_context": self._decode_json(row["acked_context_json"]),
                        "last_seen_at": row["last_seen_at"],
                        "retired_at": row["retired_at"],
                    }
                    for row in rows
                ]
                plan = compute_compaction_plan(
                    states=config["states"],
                    replicas=replicas,
                    retention_days=retention_days,
                    now=now,
                )
                for replica_id in plan["newly_retired"]:
                    await conn.execute(
                        """
                        UPDATE crdt_replicas
                        SET retired_at = $1
                        WHERE entity_id = $2 AND replica_id = $3
                        """,
                        now_iso,
                        entity_id,
                        replica_id,
                    )
                if plan["compacted_states"]:
                    await self._upsert_crdt_states(
                        conn, entity_id, plan["compacted_states"]
                    )
                return {
                    "entity_id": entity_id,
                    "retired_replicas": plan["retired_replicas"],
                    "compacted_fields": sorted(plan["compacted_states"].keys()),
                    "tombstones_removed": plan["tombstones_removed"],
                    "context_entries_removed": plan["context_entries_removed"],
                }
