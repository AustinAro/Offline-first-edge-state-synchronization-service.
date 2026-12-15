"""
SQLite Asynchronous Offline Buffer for Edge Nodes.
Maintains persistent local queue for deltas while offline,
as well as local entity baseline cache.
"""

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional
from core.models import PatchDelta, QueueItemStatus, utc_now_iso
from core.retention import normalize_retention_cutoff
from core.signatures import sign_delta, verify_delta_signature


class EdgeBuffer:
    """
    Thread-safe SQLite storage for buffering offline state changes
    and tracking entity baselines on an Edge device.
    """

    def __init__(
        self,
        db_path: str = "edge_buffer.db",
        signing_key: Optional[bytes] = None,
        signature_key_id: Optional[str] = None,
    ):
        if (signing_key is None) != (signature_key_id is None):
            raise ValueError("Signing key and key ID must be provided together")
        self.db_path = db_path
        self.signing_key = signing_key
        self.signature_key_id = signature_key_id
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _get_connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS offline_queue (
                        queue_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        delta_id TEXT UNIQUE NOT NULL,
                        entity_id TEXT NOT NULL,
                        baseline_version INTEGER NOT NULL,
                        delta_json TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'PENDING',
                        retry_count INTEGER NOT NULL DEFAULT 0,
                            priority INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        last_attempt_at TEXT,
                        error_message TEXT,
                        next_retry_at TEXT,
                        max_retry_count INTEGER NOT NULL DEFAULT 5
                    );
                """)
                queue_columns = {
                    row["name"] for row in conn.execute("PRAGMA table_info(offline_queue)").fetchall()
                }
                if "priority" not in queue_columns:
                    conn.execute(
                            "ALTER TABLE offline_queue ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
                    )
                for column, definition in {
                    "next_retry_at": "TEXT",
                    "max_retry_count": "INTEGER NOT NULL DEFAULT 5",
                }.items():
                    if column not in queue_columns:
                        conn.execute(
                            f"ALTER TABLE offline_queue ADD COLUMN {column} {definition}"
                        )
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS entity_baseline (
                        entity_id TEXT PRIMARY KEY,
                        version INTEGER NOT NULL,
                        state_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS evicted_baselines (
                        entity_id TEXT PRIMARY KEY,
                        evicted_at TEXT NOT NULL
                    );
                """)
                conn.execute("""
                    UPDATE offline_queue
                    SET status = 'FAILED',
                            error_message = 'Recovered from interrupted in-flight transmission'
                    WHERE status = 'IN_FLIGHT'
                """)
                conn.commit()

    def prepare_delta(self, delta: PatchDelta) -> PatchDelta:
        """Sign a new delta or validate its existing signature before storage."""
        if self.signing_key is None or self.signature_key_id is None:
            return delta
        if delta.signature is None:
            return sign_delta(
                delta,
                self.signing_key,
                delta.origin_node_id,
                self.signature_key_id,
            )
        if not verify_delta_signature(
            delta,
            self.signing_key,
            delta.origin_node_id,
            delta.delta_id,
        ):
            raise ValueError("Delta signature does not match configured edge key")
        return delta

    # --- Baseline State Storage ---

    def set_baseline(self, entity_id: str, version: int, state: Dict[str, Any]) -> None:
        """Cache the latest authoritative server baseline known to the edge node."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("""
                    INSERT INTO entity_baseline (entity_id, version, state_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(entity_id) DO UPDATE SET
                        version=excluded.version,
                        state_json=excluded.state_json,
                        updated_at=excluded.updated_at
                """, (entity_id, version, json.dumps(state), utc_now_iso()))
                conn.execute(
                    "DELETE FROM evicted_baselines WHERE entity_id = ?",
                    (entity_id,),
                )
                conn.commit()

    def get_baseline(self, entity_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve stored baseline state and version."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT version, state_json FROM entity_baseline WHERE entity_id = ?",
                    (entity_id,)
                ).fetchone()
                if row:
                    return {
                        "version": row["version"],
                        "state": json.loads(row["state_json"])
                    }
                return None

    def was_baseline_evicted(self, entity_id: str) -> bool:
        """Return whether retention removed a previously cached entity baseline."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM evicted_baselines WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                return row is not None

    # --- Queue Management ---

    def enqueue_delta(self, delta: PatchDelta) -> int:
        """Enqueue a newly calculated delta into the persistent SQLite buffer."""
        delta = self.prepare_delta(delta)
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.execute("""
                    INSERT INTO offline_queue (
                        delta_id, entity_id, baseline_version, delta_json,
                        status, retry_count, priority, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    delta.delta_id,
                    delta.entity_id,
                    delta.baseline_version,
                    delta.model_dump_json(),
                    QueueItemStatus.PENDING.value,
                    0,
                    delta.priority,
                    delta.created_at
                ))
                conn.commit()
                return cursor.lastrowid

    def get_pending_items(
        self,
        limit: int = 10,
        max_payload_bytes: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch pending items ready for sync worker push."""
        if limit < 0:
            raise ValueError("limit cannot be negative")
        if max_payload_bytes is not None and max_payload_bytes <= 0:
            raise ValueError("max_payload_bytes must be positive")
        if limit == 0:
            return []

        with self._lock:
            with self._get_connection() as conn:
                now = utc_now_iso()
                rows = conn.execute("""
                    SELECT queue_id, delta_id, entity_id, baseline_version, delta_json, retry_count
                    FROM offline_queue
                    WHERE status IN ('PENDING', 'FAILED')
                      AND (next_retry_at IS NULL OR next_retry_at <= ?)
                    ORDER BY priority DESC, queue_id ASC
                    LIMIT ?
                """, (now, limit)).fetchall()

                results = []
                payload_bytes = 0
                for row in rows:
                    item_bytes = len(row["delta_json"].encode("utf-8"))
                    exceeds_budget = (
                        max_payload_bytes is not None
                        and item_bytes > max_payload_bytes
                    )
                    if exceeds_budget:
                        if results:
                            break
                        results.append({
                            "queue_id": row["queue_id"],
                            "delta_id": row["delta_id"],
                            "entity_id": row["entity_id"],
                            "baseline_version": row["baseline_version"],
                            "delta": PatchDelta.model_validate_json(row["delta_json"]),
                            "retry_count": row["retry_count"],
                            "payload_bytes": item_bytes,
                            "exceeds_payload_budget": True,
                        })
                        break

                    if (
                        max_payload_bytes is not None
                        and payload_bytes + item_bytes > max_payload_bytes
                    ):
                        break

                    results.append({
                        "queue_id": row["queue_id"],
                        "delta_id": row["delta_id"],
                        "entity_id": row["entity_id"],
                        "baseline_version": row["baseline_version"],
                        "delta": PatchDelta.model_validate_json(row["delta_json"]),
                        "retry_count": row["retry_count"],
                        "payload_bytes": item_bytes,
                        "exceeds_payload_budget": False,
                    })
                    payload_bytes += item_bytes
                return results

    def mark_in_flight(self, queue_id: int) -> None:
        """Mark item as currently being transmitted over transport."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("""
                    UPDATE offline_queue
                    SET status = ?, last_attempt_at = ?
                    WHERE queue_id = ?
                """, (QueueItemStatus.IN_FLIGHT.value, utc_now_iso(), queue_id))
                conn.commit()

    def mark_synced(self, queue_id: int) -> None:
        """Mark item as successfully synchronized and resolved by server."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("""
                    UPDATE offline_queue
                    SET status = ?, last_attempt_at = ?
                    WHERE queue_id = ?
                """, (QueueItemStatus.SYNCED.value, utc_now_iso(), queue_id))
                conn.commit()

    def rebase_delta(
        self,
        queue_id: int,
        baseline_version: int,
        operations: List,
        state_snapshot: Dict[str, Any],
    ) -> PatchDelta:
        """Replace a queued delta with operations rebased onto a newer server baseline."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT delta_json FROM offline_queue WHERE queue_id = ?",
                    (queue_id,),
                ).fetchone()
                if not row:
                    raise KeyError(f"Queue item {queue_id} not found")
                original = PatchDelta.model_validate_json(row["delta_json"])
                rebased = PatchDelta(
                    delta_id=original.delta_id,
                    entity_id=original.entity_id,
                    baseline_version=baseline_version,
                    operations=operations,
                    state_snapshot=state_snapshot,
                    crdt_updates=original.crdt_updates,
                    created_at=original.created_at,
                    origin_node_id=original.origin_node_id,
                    intent_summary=original.intent_summary,
                    priority=original.priority,
                )
                rebased = self.prepare_delta(rebased)
                conn.execute(
                    """
                    UPDATE offline_queue
                    SET baseline_version = ?, delta_json = ?
                    WHERE queue_id = ?
                    """,
                    (baseline_version, rebased.model_dump_json(), queue_id),
                )
                conn.commit()
                return rebased

    def mark_failed(self, queue_id: int, error_message: str) -> None:
        """Mark item as failed and increment retry counter."""
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT retry_count, max_retry_count FROM offline_queue WHERE queue_id = ?",
                    (queue_id,),
                ).fetchone()
                retry_count = (row["retry_count"] if row else 0) + 1
                max_retry_count = row["max_retry_count"] if row else 5
                if retry_count >= max_retry_count:
                    status = QueueItemStatus.DEAD_LETTER.value
                    next_retry_at = None
                else:
                    status = QueueItemStatus.FAILED.value
                    delay_seconds = min(300, 2 ** retry_count)
                    next_retry_at = (
                        datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
                    ).isoformat()

                conn.execute("""
                    UPDATE offline_queue
                    SET status = ?, retry_count = ?,
                        last_attempt_at = ?, error_message = ?, next_retry_at = ?
                    WHERE queue_id = ?
                """, (status, retry_count, utc_now_iso(), error_message, next_retry_at, queue_id))
                conn.commit()

    def get_queue_stats(self) -> Dict[str, int]:
        """Get summary count of items by status."""
        with self._lock:
            with self._get_connection() as conn:
                rows = conn.execute("""
                    SELECT status, COUNT(*) as cnt FROM offline_queue GROUP BY status
                """).fetchall()
                stats = {status.value: 0 for status in QueueItemStatus}
                for row in rows:
                    stats[row["status"]] = row["cnt"]
                return stats

    def cleanup_retention(
        self,
        cutoff: str,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """Prune old synced records and safe-to-evict baselines explicitly."""
        normalized_cutoff = normalize_retention_cutoff(cutoff)
        protected_statuses = (
            QueueItemStatus.PENDING.value,
            QueueItemStatus.IN_FLIGHT.value,
            QueueItemStatus.FAILED.value,
            QueueItemStatus.DEAD_LETTER.value,
        )
        placeholders = ", ".join("?" for _ in protected_statuses)
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                synced_rows = conn.execute(
                    """
                    SELECT queue_id FROM offline_queue
                    WHERE status = ? AND created_at < ?
                    """,
                    (QueueItemStatus.SYNCED.value, normalized_cutoff),
                ).fetchall()
                baseline_rows = conn.execute(
                    f"""
                    SELECT baseline.entity_id FROM entity_baseline AS baseline
                    WHERE baseline.updated_at < ?
                      AND NOT EXISTS (
                          SELECT 1 FROM offline_queue AS queued
                          WHERE queued.entity_id = baseline.entity_id
                            AND queued.status IN ({placeholders})
                      )
                    """,
                    (normalized_cutoff, *protected_statuses),
                ).fetchall()

                if not dry_run:
                    conn.executemany(
                        "DELETE FROM offline_queue WHERE queue_id = ?",
                        [(row["queue_id"],) for row in synced_rows],
                    )
                    evicted_at = utc_now_iso()
                    conn.executemany(
                        """
                        INSERT INTO evicted_baselines (entity_id, evicted_at)
                        VALUES (?, ?)
                        ON CONFLICT(entity_id) DO UPDATE SET
                            evicted_at = excluded.evicted_at
                        """,
                        [(row["entity_id"], evicted_at) for row in baseline_rows],
                    )
                    conn.executemany(
                        "DELETE FROM entity_baseline WHERE entity_id = ?",
                        [(row["entity_id"],) for row in baseline_rows],
                    )
                    conn.commit()
                else:
                    conn.rollback()

                return {
                    "dry_run": dry_run,
                    "cutoff": normalized_cutoff,
                    "synced_queue_records": len(synced_rows),
                    "stale_baselines": len(baseline_rows),
                    "protected_unsynced_records": sum(
                        self._count_status(conn, status)
                        for status in protected_statuses
                    ),
                }

    @staticmethod
    def _count_status(conn: sqlite3.Connection, status: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM offline_queue WHERE status = ?",
            (status,),
        ).fetchone()
        return row["count"]

    def clear_all(self) -> None:
        """Purge buffer tables (useful for tests and resets)."""
        with self._lock:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM offline_queue")
                conn.execute("DELETE FROM entity_baseline")
                conn.execute("DELETE FROM evicted_baselines")
                conn.commit()
