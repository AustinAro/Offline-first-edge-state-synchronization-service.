"""
Authoritative Global Database for Central Server.
Stores persistent master entity records, version numbers, and audit histories.
"""

import json
import sqlite3
import threading
from typing import Any, Dict, List, Optional
from core.models import AuditLogEntry, utc_now_iso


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
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS entities (
                        entity_id TEXT PRIMARY KEY,
                        version INTEGER NOT NULL DEFAULT 1,
                        state_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        log_id TEXT PRIMARY KEY,
                        entity_id TEXT NOT NULL,
                        from_version INTEGER NOT NULL,
                        to_version INTEGER NOT NULL,
                        trigger_node_id TEXT NOT NULL,
                        was_conflict BOOLEAN NOT NULL,
                        resolution_type TEXT NOT NULL,
                        notes TEXT,
                        created_at TEXT NOT NULL
                    );
                """)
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
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_audit_entity_created "
                    "ON audit_logs(entity_id, created_at)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sync_created "
                    "ON sync_results(created_at)"
                )
                conn.commit()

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

    def initialize_entity(self, entity_id: str, initial_state: Dict[str, Any], initial_version: int = 1) -> Dict[str, Any]:
        """Initialize or overwrite an entity record."""
        with self._lock:
            with self._get_connection() as conn:
                now = utc_now_iso()
                conn.execute("""
                    INSERT INTO entities (entity_id, version, state_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(entity_id) DO UPDATE SET
                        version = excluded.version,
                        state_json = excluded.state_json,
                        updated_at = excluded.updated_at
                """, (entity_id, initial_version, json.dumps(initial_state), now, now))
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
        notes: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Atomically increment version, persist new state, and record an audit log.
        """
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT version FROM entities WHERE entity_id = ?",
                    (entity_id,)
                ).fetchone()

                current_version = row["version"] if row else 0

                # If expected_version is given and doesn't match, raise concurrency error
                if expected_version is not None and expected_version != current_version:
                    raise ValueError(
                        f"Concurrency error: expected version {expected_version} but server is at {current_version}"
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
                conn.execute("""
                    INSERT INTO audit_logs (
                        log_id, entity_id, from_version, to_version,
                        trigger_node_id, was_conflict, resolution_type, notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    audit.log_id,
                    audit.entity_id,
                    audit.from_version,
                    audit.to_version,
                    audit.trigger_node_id,
                    audit.was_conflict,
                    audit.resolution_type,
                    audit.notes,
                    audit.created_at
                ))

                conn.commit()

                return {
                    "entity_id": entity_id,
                    "version": next_version,
                    "state": new_state,
                    "updated_at": now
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
                conn.commit()
