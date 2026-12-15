"""
Authoritative Global Database for Central Server.
Stores persistent master entity records, version numbers, and audit histories.
"""

import json
import hashlib
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional
from core.models import (
    AuditLogEntry,
    CrdtFieldUpdate,
    MultiValueRegisterState,
    ReplicatedListState,
    utc_now_iso,
)

AUDIT_CHAIN_GENESIS_HASH = "0" * 64
AUDIT_CHAIN_HASH_VERSION = 1
CRDT_STATE_FORMAT_VERSION = 1


class GlobalDatabase:
    """
    Authoritative persistence layer storing master states and revision audits.
    """

    def __init__(self, db_path: str = "global_state.db"):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._get_connection() as conn:
                conn.execute(f"""
                    CREATE TABLE IF NOT EXISTS entities (
                        entity_id TEXT PRIMARY KEY,
                        version INTEGER NOT NULL DEFAULT 1,
                        state_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        audit_head_hash TEXT NOT NULL DEFAULT '{AUDIT_CHAIN_GENESIS_HASH}',
                        audit_head_version INTEGER NOT NULL DEFAULT 1
                    );
                """)
                conn.execute(f"""
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        log_id TEXT PRIMARY KEY,
                        entity_id TEXT NOT NULL,
                        from_version INTEGER NOT NULL,
                        to_version INTEGER NOT NULL,
                        trigger_node_id TEXT NOT NULL,
                        was_conflict BOOLEAN NOT NULL,
                        resolution_type TEXT NOT NULL,
                        notes TEXT,
                        created_at TEXT NOT NULL,
                        previous_hash TEXT NOT NULL DEFAULT '{AUDIT_CHAIN_GENESIS_HASH}',
                        chain_hash TEXT NOT NULL DEFAULT '',
                        hash_version INTEGER NOT NULL DEFAULT 1
                    );
                """)
                entity_columns = {
                    row["name"] for row in conn.execute(
                        "PRAGMA table_info(entities)"
                    ).fetchall()
                }
                if "audit_head_hash" not in entity_columns:
                    conn.execute(
                        "ALTER TABLE entities ADD COLUMN audit_head_hash "
                        f"TEXT NOT NULL DEFAULT '{AUDIT_CHAIN_GENESIS_HASH}'"
                    )
                if "audit_head_version" not in entity_columns:
                    conn.execute(
                        "ALTER TABLE entities ADD COLUMN audit_head_version "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                audit_columns = {
                    row["name"] for row in conn.execute(
                        "PRAGMA table_info(audit_logs)"
                    ).fetchall()
                }
                if "previous_hash" not in audit_columns:
                    conn.execute(
                        "ALTER TABLE audit_logs ADD COLUMN previous_hash "
                        f"TEXT NOT NULL DEFAULT '{AUDIT_CHAIN_GENESIS_HASH}'"
                    )
                if "chain_hash" not in audit_columns:
                    conn.execute(
                        "ALTER TABLE audit_logs ADD COLUMN chain_hash "
                        "TEXT NOT NULL DEFAULT ''"
                    )
                if "hash_version" not in audit_columns:
                    conn.execute(
                        "ALTER TABLE audit_logs ADD COLUMN hash_version "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS sync_results (
                        sync_id TEXT PRIMARY KEY,
                        response_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS sync_fingerprints (
                        sync_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS crdt_policies (
                        entity_id TEXT PRIMARY KEY,
                        policy_version INTEGER NOT NULL,
                        fields_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS crdt_states (
                        entity_id TEXT NOT NULL,
                        field_path TEXT NOT NULL,
                        crdt_kind TEXT NOT NULL,
                        format_version INTEGER NOT NULL,
                        state_json TEXT NOT NULL,
                        PRIMARY KEY (entity_id, field_path)
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS crdt_replicas (
                        entity_id TEXT NOT NULL,
                        replica_id TEXT NOT NULL,
                        acked_context_json TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        retired_at TEXT,
                        PRIMARY KEY (entity_id, replica_id)
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS revoked_service_tokens (
                        token_id TEXT PRIMARY KEY,
                        expires_at INTEGER NOT NULL,
                        revoked_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS api_rate_limits (
                        bucket_key TEXT PRIMARY KEY,
                        window_start INTEGER NOT NULL,
                        request_count INTEGER NOT NULL
                    );
                """)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_audit_entity_created "
                    "ON audit_logs(entity_id, created_at)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sync_created "
                    "ON sync_results(created_at)"
                )
                self._migrate_audit_chain(conn)
                conn.commit()

    @staticmethod
    def _audit_chain_hash(audit: Dict[str, Any], previous_hash: str) -> str:
        canonical = json.dumps(
            {
                "hash_version": AUDIT_CHAIN_HASH_VERSION,
                "previous_hash": previous_hash,
                "log_id": audit["log_id"],
                "entity_id": audit["entity_id"],
                "from_version": audit["from_version"],
                "to_version": audit["to_version"],
                "trigger_node_id": audit["trigger_node_id"],
                "was_conflict": bool(audit["was_conflict"]),
                "resolution_type": audit["resolution_type"],
                "notes": audit["notes"],
                "created_at": audit["created_at"],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _migrate_audit_chain(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            """
            SELECT * FROM audit_logs
            ORDER BY entity_id, created_at, log_id
            """
        ).fetchall()
        grouped: Dict[str, List[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(row["entity_id"], []).append(row)

        for entity_id, audit_rows in grouped.items():
            entity = conn.execute(
                "SELECT audit_head_version FROM entities WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
            has_legacy_rows = any(
                row["hash_version"] != AUDIT_CHAIN_HASH_VERSION
                or not row["chain_hash"]
                for row in audit_rows
            )
            needs_entity_head = entity is not None and entity["audit_head_version"] == 0
            if not has_legacy_rows and not needs_entity_head:
                continue

            previous_hash = AUDIT_CHAIN_GENESIS_HASH
            for row in audit_rows:
                audit_data = dict(row)
                chain_hash = self._audit_chain_hash(audit_data, previous_hash)
                conn.execute(
                    """
                    UPDATE audit_logs
                    SET previous_hash = ?, chain_hash = ?, hash_version = ?
                    WHERE log_id = ?
                    """,
                    (
                        previous_hash,
                        chain_hash,
                        AUDIT_CHAIN_HASH_VERSION,
                        row["log_id"],
                    ),
                )
                previous_hash = chain_hash

            if entity is not None and entity["audit_head_version"] == 0:
                conn.execute(
                    """
                    UPDATE entities
                    SET audit_head_hash = ?, audit_head_version = ?
                    WHERE entity_id = ?
                    """,
                    (previous_hash, AUDIT_CHAIN_HASH_VERSION, entity_id),
                )

        conn.execute(
            """
            UPDATE entities
            SET audit_head_hash = ?, audit_head_version = ?
            WHERE audit_head_version = 0
            """,
            (AUDIT_CHAIN_GENESIS_HASH, AUDIT_CHAIN_HASH_VERSION),
        )

    def backup_to(self, destination: str) -> None:
        """Create a consistent SQLite backup at destination."""
        with self._lock:
            with self._get_connection() as source:
                destination_conn = sqlite3.connect(destination)
                try:
                    source.backup(destination_conn)
                    destination_conn.commit()
                finally:
                    destination_conn.close()

    def compact_storage(self, dry_run: bool = True) -> Dict[str, Any]:
        """Report or reclaim SQLite free pages without pruning logical records."""
        with self._lock:
            with self._get_connection() as conn:
                page_size = conn.execute("PRAGMA page_size").fetchone()[0]
                page_count = conn.execute("PRAGMA page_count").fetchone()[0]
                freelist_count = conn.execute(
                    "PRAGMA freelist_count"
                ).fetchone()[0]
                file_bytes_before = (
                    os.path.getsize(self.db_path)
                    if os.path.isfile(self.db_path)
                    else None
                )
                if not dry_run:
                    conn.execute("VACUUM")
                    page_count = conn.execute("PRAGMA page_count").fetchone()[0]
                    freelist_count = conn.execute(
                        "PRAGMA freelist_count"
                    ).fetchone()[0]
                file_bytes_after = (
                    os.path.getsize(self.db_path)
                    if os.path.isfile(self.db_path)
                    else None
                )
                return {
                    "dry_run": dry_run,
                    "file_bytes_before": file_bytes_before,
                    "file_bytes_after": file_bytes_after,
                    "page_size": page_size,
                    "page_count": page_count,
                    "reclaimable_pages": freelist_count,
                    "reclaimable_bytes": freelist_count * page_size,
                }

    def get_sync_result(self, sync_id: str) -> Optional[Dict[str, Any]]:
        """Return the cached result for an already processed sync request."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT response_json FROM sync_results WHERE sync_id = ?",
                    (sync_id,)
                ).fetchone()
                return json.loads(row["response_json"]) if row else None

    def record_sync_result(self, sync_id: str, response: Dict[str, Any]) -> None:
        """Persist an idempotency result for a sync request."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO sync_results (sync_id, response_json, created_at)
                    VALUES (?, ?, ?)
                """, (sync_id, json.dumps(response), utc_now_iso()))
                conn.commit()

    def record_sync_fingerprint(self, sync_id: str, fingerprint: str) -> None:
        """Bind a sync ID to its canonical payload fingerprint."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO sync_fingerprints (
                        sync_id, fingerprint, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (sync_id, fingerprint, utc_now_iso()),
                )
                conn.commit()

    def get_sync_fingerprint(self, sync_id: str) -> Optional[str]:
        """Return the payload fingerprint previously associated with a sync ID."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT fingerprint FROM sync_fingerprints WHERE sync_id = ?",
                    (sync_id,),
                ).fetchone()
                return row["fingerprint"] if row else None

    def get_entity(self, entity_id: str) -> Optional[Dict[str, Any]]:
        """Fetch current entity state and version."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT version, state_json, updated_at FROM entities WHERE entity_id = ?",
                    (entity_id,)
                ).fetchone()
                if row:
                    return {
                        "entity_id": entity_id,
                        "version": row["version"],
                        "state": json.loads(row["state_json"]),
                        "updated_at": row["updated_at"]
                    }
                return None

    def get_crdt_configuration(self, entity_id: str) -> Dict[str, Any]:
        """Return the versioned field policy and persisted per-field CRDT state."""
        with self._lock:
            with self._get_connection() as conn:
                return self._load_crdt_configuration(conn, entity_id)

    def _load_crdt_configuration(
        self,
        conn: sqlite3.Connection,
        entity_id: str,
    ) -> Dict[str, Any]:
        policy = conn.execute(
            """
            SELECT policy_version, fields_json
            FROM crdt_policies WHERE entity_id = ?
            """,
            (entity_id,),
        ).fetchone()
        if policy is None:
            return {
                "entity_id": entity_id,
                "policy_version": 0,
                "fields": {},
                "states": {},
            }

        policy_version = policy["policy_version"]
        fields = json.loads(policy["fields_json"])
        state_rows = conn.execute(
            """
            SELECT field_path, crdt_kind, format_version, state_json
            FROM crdt_states WHERE entity_id = ? ORDER BY field_path
            """,
            (entity_id,),
        ).fetchall()
        states = {}
        for row in state_rows:
            if row["format_version"] != CRDT_STATE_FORMAT_VERSION:
                raise ValueError(
                    f"Unsupported CRDT metadata format for field '{row['field_path']}'"
                )
            state_data = json.loads(row["state_json"])
            if row["crdt_kind"] == "ordered_list":
                state = ReplicatedListState.model_validate(state_data)
            elif row["crdt_kind"] == "multi_value_register":
                state = MultiValueRegisterState.model_validate(state_data)
            else:
                raise ValueError(
                    f"Unsupported CRDT type for field '{row['field_path']}'"
                )
            states[row["field_path"]] = CrdtFieldUpdate(
                policy_version=policy_version,
                kind=row["crdt_kind"],
                state=state,
            )

        if set(states) != set(fields) or any(
            states[path].kind != kind
            for path, kind in fields.items()
        ):
            raise ValueError("Persisted CRDT states do not match the field policy")

        return {
            "entity_id": entity_id,
            "policy_version": policy_version,
            "fields": fields,
            "states": states,
        }

    def configure_crdt_policy(
        self,
        entity_id: str,
        fields: Dict[str, str],
        initial_states: Dict[str, CrdtFieldUpdate],
        expected_policy_version: int,
        expected_entity_version: int,
    ) -> Dict[str, Any]:
        """Add immutable field policies and their initial states atomically."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                entity = conn.execute(
                    "SELECT version FROM entities WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                if entity is None:
                    raise KeyError(f"Entity '{entity_id}' does not exist")
                if entity["version"] != expected_entity_version:
                    raise ValueError("Entity state changed; reload it and retry")

                policy = conn.execute(
                    """
                    SELECT policy_version, fields_json
                    FROM crdt_policies WHERE entity_id = ?
                    """,
                    (entity_id,),
                ).fetchone()
                current_version = policy["policy_version"] if policy else 0
                current_fields = json.loads(policy["fields_json"]) if policy else {}
                if current_version != expected_policy_version:
                    raise ValueError("CRDT policy changed; reload it and retry")
                if any(
                    fields.get(path) != kind
                    for path, kind in current_fields.items()
                ):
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
                    if (
                        update.kind != fields[path]
                        or update.policy_version != next_version
                    ):
                        raise ValueError(
                            f"Initial CRDT state for '{path}' does not match the policy"
                        )

                if new_paths:
                    conn.execute(
                        """
                        INSERT INTO crdt_policies (
                            entity_id, policy_version, fields_json, updated_at
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT(entity_id) DO UPDATE SET
                            policy_version = excluded.policy_version,
                            fields_json = excluded.fields_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            entity_id,
                            next_version,
                            json.dumps(fields, sort_keys=True),
                            utc_now_iso(),
                        ),
                    )
                    self._upsert_crdt_states(conn, entity_id, initial_states)

                conn.commit()
                return self._load_crdt_configuration(conn, entity_id)

    @staticmethod
    def _upsert_crdt_states(
        conn: sqlite3.Connection,
        entity_id: str,
        states: Dict[str, CrdtFieldUpdate],
    ) -> None:
        for field_path, update in states.items():
            conn.execute(
                """
                INSERT INTO crdt_states (
                    entity_id, field_path, crdt_kind, format_version, state_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_id, field_path) DO UPDATE SET
                    crdt_kind = excluded.crdt_kind,
                    format_version = excluded.format_version,
                    state_json = excluded.state_json
                """,
                (
                    entity_id,
                    field_path,
                    update.kind,
                    CRDT_STATE_FORMAT_VERSION,
                    json.dumps(
                        update.state.model_dump(mode="json"),
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ),
                ),
            )

    def initialize_entity(self, entity_id: str, initial_state: Dict[str, Any], initial_version: int = 1) -> Dict[str, Any]:
        """Initialize or overwrite an entity record."""
        with self._lock:
            with self._get_connection() as conn:
                policy = conn.execute(
                    "SELECT 1 FROM crdt_policies WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                if policy:
                    raise ValueError(
                        "An entity with CRDT field policies cannot be reinitialized"
                    )
                now = utc_now_iso()
                conn.execute("""
                    INSERT INTO entities (
                        entity_id, version, state_json, created_at, updated_at,
                        audit_head_hash, audit_head_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(entity_id) DO UPDATE SET
                        version = excluded.version,
                        state_json = excluded.state_json,
                        updated_at = excluded.updated_at
                """, (
                    entity_id,
                    initial_version,
                    json.dumps(initial_state),
                    now,
                    now,
                    AUDIT_CHAIN_GENESIS_HASH,
                    AUDIT_CHAIN_HASH_VERSION,
                ))
                conn.commit()

                return {
                    "entity_id": entity_id,
                    "version": initial_version,
                    "state": initial_state,
                    "updated_at": now
                }

    def commit_state(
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
        """
        Atomically increment version, persist new state, and record an audit log.
        """
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    """
                    SELECT version, audit_head_hash, audit_head_version
                    FROM entities WHERE entity_id = ?
                    """,
                    (entity_id,)
                ).fetchone()

                current_version = row["version"] if row else 0
                previous_hash = (
                    row["audit_head_hash"]
                    if row and row["audit_head_version"] == AUDIT_CHAIN_HASH_VERSION
                    else AUDIT_CHAIN_GENESIS_HASH
                )

                # If expected_version is given and doesn't match, raise concurrency error
                if expected_version is not None and expected_version != current_version:
                    raise ValueError(
                        f"Concurrency error: expected version {expected_version} but server is at {current_version}"
                    )

                policy = None
                if crdt_updates or expected_crdt_policy_version is not None:
                    policy = conn.execute(
                        """
                        SELECT policy_version, fields_json
                        FROM crdt_policies WHERE entity_id = ?
                        """,
                        (entity_id,),
                    ).fetchone()
                actual_policy_version = (
                    policy["policy_version"] if policy else 0
                )
                if (
                    expected_crdt_policy_version is not None
                    and actual_policy_version != expected_crdt_policy_version
                ):
                    raise ValueError("CRDT policy changed; reload it and retry")

                if crdt_updates:
                    if policy is None:
                        raise ValueError("CRDT updates require a configured field policy")
                    policy_fields = json.loads(policy["fields_json"])
                    for field_path, update in crdt_updates.items():
                        if policy_fields.get(field_path) != update.kind:
                            raise ValueError(
                                f"CRDT update for '{field_path}' does not match its policy"
                            )
                        if update.policy_version != policy["policy_version"]:
                            raise ValueError(
                                "CRDT policy changed; reload it and retry"
                            )

                next_version = current_version + 1
                now = utc_now_iso()

                conn.execute("""
                    INSERT INTO entities (entity_id, version, state_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(entity_id) DO UPDATE SET
                        version = excluded.version,
                        state_json = excluded.state_json,
                        updated_at = excluded.updated_at
                """, (entity_id, next_version, json.dumps(new_state), now, now))

                # Record audit log
                audit = AuditLogEntry(
                    entity_id=entity_id,
                    from_version=current_version,
                    to_version=next_version,
                    trigger_node_id=trigger_node_id,
                    was_conflict=was_conflict,
                    resolution_type=resolution_type,
                    notes=notes
                )
                audit_data = audit.model_dump(mode="json")
                chain_hash = self._audit_chain_hash(audit_data, previous_hash)
                conn.execute(
                    """
                    INSERT INTO audit_logs (
                        log_id, entity_id, from_version, to_version,
                        trigger_node_id, was_conflict, resolution_type, notes,
                        created_at, previous_hash, chain_hash, hash_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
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
                    ),
                )
                conn.execute("""
                    UPDATE entities
                    SET audit_head_hash = ?, audit_head_version = ?
                    WHERE entity_id = ?
                """, (chain_hash, AUDIT_CHAIN_HASH_VERSION, entity_id))
                if crdt_updates:
                    self._upsert_crdt_states(conn, entity_id, crdt_updates)

                if sync_id and sync_response:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO sync_results (
                            sync_id, response_json, created_at
                        ) VALUES (?, ?, ?)
                        """,
                        (
                            sync_id,
                            json.dumps(sync_response, allow_nan=False),
                            now,
                        ),
                    )

                conn.commit()

                return {
                    "entity_id": entity_id,
                    "version": next_version,
                    "state": new_state,
                    "updated_at": now
                }

    def verify_audit_chain(
        self,
        entity_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify per-entity audit chains against their stored entity heads."""
        with self._lock:
            with self._get_connection() as conn:
                if entity_id is None:
                    entities = conn.execute(
                        """
                        SELECT entity_id, audit_head_hash, audit_head_version
                        FROM entities ORDER BY entity_id
                        """
                    ).fetchall()
                    rows = conn.execute(
                        """
                        SELECT * FROM audit_logs
                        ORDER BY entity_id, created_at, log_id
                        """
                    ).fetchall()
                else:
                    entities = conn.execute(
                        """
                        SELECT entity_id, audit_head_hash, audit_head_version
                        FROM entities WHERE entity_id = ?
                        """,
                        (entity_id,),
                    ).fetchall()
                    rows = conn.execute(
                        """
                        SELECT * FROM audit_logs WHERE entity_id = ?
                        ORDER BY created_at, log_id
                        """,
                        (entity_id,),
                    ).fetchall()

                entity_heads = {row["entity_id"]: row for row in entities}
                grouped: Dict[str, List[sqlite3.Row]] = {}
                for row in rows:
                    grouped.setdefault(row["entity_id"], []).append(row)
                checked = 0

                for current_entity_id in sorted(
                    set(entity_heads).union(grouped)
                ):
                    head = entity_heads.get(current_entity_id)
                    if head is None:
                        return {
                            "valid": False,
                            "entries_checked": checked,
                            "failure": {
                                "entity_id": current_entity_id,
                                "log_id": None,
                                "reason": "Audit entries have no matching entity head.",
                            },
                        }
                    if head["audit_head_version"] != AUDIT_CHAIN_HASH_VERSION:
                        return {
                            "valid": False,
                            "entries_checked": checked,
                            "failure": {
                                "entity_id": current_entity_id,
                                "log_id": None,
                                "reason": "Entity audit head has an unsupported hash version.",
                            },
                        }

                    audit_rows = grouped.get(current_entity_id, [])
                    rows_by_previous_hash: Dict[str, sqlite3.Row] = {}
                    for audit_row in audit_rows:
                        if audit_row["hash_version"] != AUDIT_CHAIN_HASH_VERSION:
                            return {
                                "valid": False,
                                "entries_checked": checked,
                                "failure": {
                                    "entity_id": current_entity_id,
                                    "log_id": audit_row["log_id"],
                                    "reason": "Audit entry has an unsupported hash version.",
                                },
                            }
                        previous = audit_row["previous_hash"]
                        if previous in rows_by_previous_hash:
                            return {
                                "valid": False,
                                "entries_checked": checked,
                                "failure": {
                                    "entity_id": current_entity_id,
                                    "log_id": audit_row["log_id"],
                                    "reason": "Audit chain has multiple entries after the same previous hash.",
                                },
                            }

                        rows_by_previous_hash[previous] = audit_row

                    previous_hash = AUDIT_CHAIN_GENESIS_HASH
                    visited_hashes = set()
                    while previous_hash in rows_by_previous_hash:
                        audit_row = rows_by_previous_hash[previous_hash]
                        if audit_row["chain_hash"] in visited_hashes:
                            return {
                                "valid": False,
                                "entries_checked": checked,
                                "failure": {
                                    "entity_id": current_entity_id,
                                    "log_id": audit_row["log_id"],
                                    "reason": "Audit chain contains a cycle.",
                                },
                            }
                        expected_hash = self._audit_chain_hash(
                            dict(audit_row),
                            previous_hash,
                        )
                        if audit_row["chain_hash"] != expected_hash:
                            return {
                                "valid": False,
                                "entries_checked": checked,
                                "failure": {
                                    "entity_id": current_entity_id,
                                    "log_id": audit_row["log_id"],
                                    "reason": "Audit entry content hash does not match.",
                                },
                            }
                        visited_hashes.add(audit_row["chain_hash"])
                        previous_hash = expected_hash
                        checked += 1

                    if len(visited_hashes) != len(audit_rows):
                        return {
                            "valid": False,
                            "entries_checked": checked,
                            "failure": {
                                "entity_id": current_entity_id,
                                "log_id": None,
                                "reason": "Audit chain contains disconnected entries.",
                            },
                        }

                    if head["audit_head_hash"] != previous_hash:
                        return {
                            "valid": False,
                            "entries_checked": checked,
                            "failure": {
                                "entity_id": current_entity_id,
                                "log_id": None,
                                "reason": "Entity audit head does not match the chain.",
                            },
                        }

                return {
                    "valid": True,
                    "entries_checked": checked,
                    "failure": None,
                }

    def list_audit_logs(self, entity_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Query audit log history."""
        with self._lock:
            with self._get_connection() as conn:
                if entity_id:
                    rows = conn.execute("""
                        SELECT * FROM audit_logs WHERE entity_id = ? ORDER BY created_at DESC LIMIT ?
                    """, (entity_id, limit)).fetchall()
                else:
                    rows = conn.execute("""
                        SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?
                    """, (limit,)).fetchall()

                return [dict(r) for r in rows]

    def clear_all(self) -> None:
        """Clear all entity records and audits."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM entities")
                conn.execute("DELETE FROM audit_logs")
                conn.execute("DELETE FROM sync_results")
                conn.execute("DELETE FROM sync_fingerprints")
                conn.execute("DELETE FROM crdt_states")
                conn.execute("DELETE FROM crdt_policies")
                conn.execute("DELETE FROM crdt_replicas")
                conn.commit()

    def record_crdt_replica_ack(
        self,
        entity_id: str,
        replica_id: str,
        observed_context: Dict[str, int],
        last_seen_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record or update a replica's acknowledged CRDT context, rejecting retired replicas."""
        from core.retention import CRDT_REPLICA_RETENTION_DAYS, is_replica_expired

        now_iso = last_seen_at or utc_now_iso()
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    """
                    SELECT acked_context_json, last_seen_at, retired_at
                    FROM crdt_replicas
                    WHERE entity_id = ? AND replica_id = ?
                    """,
                    (entity_id, replica_id),
                ).fetchone()
                if row is not None:
                    if row["retired_at"] is not None or is_replica_expired(
                        row["last_seen_at"],
                        retention_days=CRDT_REPLICA_RETENTION_DAYS,
                    ):
                        if row["retired_at"] is None:
                            conn.execute(
                                """
                                UPDATE crdt_replicas
                                SET retired_at = ?
                                WHERE entity_id = ? AND replica_id = ?
                                """,
                                (now_iso, entity_id, replica_id),
                            )
                            conn.commit()
                        raise ValueError(
                            f"Replica '{replica_id}' is retired after exceeding the "
                            f"{CRDT_REPLICA_RETENTION_DAYS}-day offline retention window."
                        )
                    existing_ctx = json.loads(row["acked_context_json"])
                else:
                    existing_ctx = {}

                merged_ctx = dict(existing_ctx)
                for key, counter in observed_context.items():
                    merged_ctx[key] = max(int(merged_ctx.get(key, 0)), int(counter))

                conn.execute(
                    """
                    INSERT INTO crdt_replicas (
                        entity_id, replica_id, acked_context_json, last_seen_at, retired_at
                    ) VALUES (?, ?, ?, ?, NULL)
                    ON CONFLICT(entity_id, replica_id) DO UPDATE SET
                        acked_context_json = excluded.acked_context_json,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (entity_id, replica_id, json.dumps(merged_ctx, sort_keys=True), now_iso),
                )
                conn.commit()
                return {
                    "entity_id": entity_id,
                    "replica_id": replica_id,
                    "acked_context": merged_ctx,
                    "last_seen_at": now_iso,
                    "retired_at": None,
                }

    def list_crdt_replicas(self, entity_id: str) -> List[Dict[str, Any]]:
        """List all tracked CRDT replicas for an entity."""
        with self._lock:
            with self._get_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT entity_id, replica_id, acked_context_json, last_seen_at, retired_at
                    FROM crdt_replicas
                    WHERE entity_id = ?
                    ORDER BY replica_id
                    """,
                    (entity_id,),
                ).fetchall()
                return [
                    {
                        "entity_id": row["entity_id"],
                        "replica_id": row["replica_id"],
                        "acked_context": json.loads(row["acked_context_json"]),
                        "last_seen_at": row["last_seen_at"],
                        "retired_at": row["retired_at"],
                    }
                    for row in rows
                ]

    def compact_crdt_entity(
        self,
        entity_id: str,
        retention_days: int = 90,
        now=None,
    ) -> Dict[str, Any]:
        """Retire expired replicas and prune causally stable CRDT metadata."""
        from server.crdt_sync import compute_compaction_plan

        now_iso = now.isoformat() if now is not None else utc_now_iso()
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                config = self._load_crdt_configuration(conn, entity_id)
                replica_rows = conn.execute(
                    """
                    SELECT replica_id, acked_context_json, last_seen_at, retired_at
                    FROM crdt_replicas
                    WHERE entity_id = ?
                    ORDER BY replica_id
                    """,
                    (entity_id,),
                ).fetchall()
                replicas = [
                    {
                        "replica_id": row["replica_id"],
                        "acked_context": json.loads(row["acked_context_json"]),
                        "last_seen_at": row["last_seen_at"],
                        "retired_at": row["retired_at"],
                    }
                    for row in replica_rows
                ]
                plan = compute_compaction_plan(
                    states=config["states"],
                    replicas=replicas,
                    retention_days=retention_days,
                    now=now,
                )
                for replica_id in plan["newly_retired"]:
                    conn.execute(
                        """
                        UPDATE crdt_replicas
                        SET retired_at = ?
                        WHERE entity_id = ? AND replica_id = ?
                        """,
                        (now_iso, entity_id, replica_id),
                    )
                if plan["compacted_states"]:
                    self._upsert_crdt_states(conn, entity_id, plan["compacted_states"])
                conn.commit()
                return {
                    "entity_id": entity_id,
                    "retired_replicas": plan["retired_replicas"],
                    "compacted_fields": sorted(plan["compacted_states"].keys()),
                    "tombstones_removed": plan["tombstones_removed"],
                    "context_entries_removed": plan["context_entries_removed"],
                }

    def is_token_revoked(self, token_id: str) -> bool:
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM revoked_service_tokens WHERE token_id = ?",
                    (token_id,),
                ).fetchone()
                return row is not None

    def revoke_service_token(self, token_id: str, expires_at: int) -> None:
        with self._lock:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO revoked_service_tokens (
                        token_id, expires_at, revoked_at
                    ) VALUES (?, ?, ?)
                    """,
                    (token_id, expires_at, utc_now_iso()),
                )
                conn.commit()

    def consume_rate_limit(
        self,
        bucket_key: str,
        limit: int,
        window_seconds: int,
    ) -> bool:
        import time
        if limit < 1 or window_seconds < 1:
            raise ValueError("Rate-limit values must be positive.")
        now = int(time.time())
        window_start = now - (now % window_seconds)
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO api_rate_limits(bucket_key, window_start, request_count)
                    VALUES (?, ?, 1)
                    ON CONFLICT(bucket_key) DO UPDATE SET
                        request_count = CASE
                            WHEN api_rate_limits.window_start = excluded.window_start
                            THEN api_rate_limits.request_count + 1
                            ELSE 1
                        END,
                        window_start = excluded.window_start
                    """,
                    (bucket_key, window_start),
                )
                count = conn.execute(
                    "SELECT request_count FROM api_rate_limits WHERE bucket_key = ?",
                    (bucket_key,),
                ).fetchone()["request_count"]
                conn.commit()
        return count <= limit
