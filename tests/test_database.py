import os
import sqlite3
import shutil
import tempfile
import unittest
from server.database import GlobalDatabase


class TestGlobalDatabase(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "global.db")
        self.db = GlobalDatabase(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_stale_version_commit_is_rejected(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "WARNING"},
            trigger_node_id="node-1",
            was_conflict=False,
            resolution_type="DIRECT",
        )

    def test_rate_limit_counts_requests_within_window(self):
        self.assertTrue(self.db.consume_rate_limit("node:one", limit=2, window_seconds=60))
        self.assertTrue(self.db.consume_rate_limit("node:one", limit=2, window_seconds=60))
        self.assertFalse(self.db.consume_rate_limit("node:one", limit=2, window_seconds=60))

        with self.assertRaises(ValueError):
            self.db.commit_state(
                "incident",
                expected_version=1,
                new_state={"status": "CRITICAL"},
                trigger_node_id="node-2",
                was_conflict=False,
                resolution_type="DIRECT",
            )

    def test_state_audit_and_sync_result_are_persisted(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        committed = self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "WARNING"},
            trigger_node_id="node-1",
            was_conflict=False,
            resolution_type="DIRECT",
        )
        self.db.record_sync_result(
            "sync-1",
            {"entity_id": "incident", "new_version": committed["version"]},
        )

        self.assertEqual(self.db.get_entity("incident")["version"], 2)
        self.assertEqual(len(self.db.list_audit_logs("incident")), 1)
        self.assertEqual(
            self.db.get_sync_result("sync-1")["new_version"],
            2,
        )

    def test_backup_contains_entity_state(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        backup_path = os.path.join(self.test_dir, "backup.db")
        self.db.backup_to(backup_path)

        restored = GlobalDatabase(backup_path)
        self.assertEqual(
            restored.get_entity("incident")["state"]["status"],
            "STABLE",
        )

    def test_compaction_reports_dry_run_and_preserves_logical_records(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "WARNING"},
            trigger_node_id="node-1",
            was_conflict=False,
            resolution_type="DIRECT",
        )

        report = self.db.compact_storage(dry_run=True)
        self.assertTrue(report["dry_run"])
        self.assertGreater(report["page_size"], 0)
        self.assertGreaterEqual(report["reclaimable_bytes"], 0)
        self.assertEqual(self.db.get_entity("incident")["version"], 2)

        compacted = self.db.compact_storage(dry_run=False)
        self.assertFalse(compacted["dry_run"])
        self.assertEqual(self.db.get_entity("incident")["version"], 2)
        self.assertEqual(len(self.db.list_audit_logs("incident")), 1)
        self.assertTrue(self.db.verify_audit_chain("incident")["valid"])

    def test_audit_chain_verifies_and_detects_modified_entry(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        for version in (1, 2):
            self.db.commit_state(
                "incident",
                expected_version=version,
                new_state={"status": "WARNING"},
                trigger_node_id=f"node-{version}",
                was_conflict=False,
                resolution_type="DIRECT",
            )

        self.assertTrue(self.db.verify_audit_chain()["valid"])
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE audit_logs SET notes = 'tampered' WHERE from_version = 1"
            )

        result = self.db.verify_audit_chain("incident")
        self.assertFalse(result["valid"])
        self.assertEqual(result["failure"]["entity_id"], "incident")

    def test_audit_chain_head_detects_deleted_final_entry(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "WARNING"},
            trigger_node_id="node-1",
            was_conflict=False,
            resolution_type="DIRECT",
        )
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM audit_logs WHERE entity_id = 'incident'")

        result = self.db.verify_audit_chain("incident")
        self.assertFalse(result["valid"])
        self.assertIn("head", result["failure"]["reason"])

    def test_audit_chain_detects_deleted_middle_link(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        for version in (1, 2):
            self.db.commit_state(
                "incident",
                expected_version=version,
                new_state={"status": "WARNING"},
                trigger_node_id=f"node-{version}",
                was_conflict=False,
                resolution_type="DIRECT",
            )
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "DELETE FROM audit_logs WHERE entity_id = 'incident' AND from_version = 1"
            )

        result = self.db.verify_audit_chain("incident")
        self.assertFalse(result["valid"])
        self.assertIn("disconnected", result["failure"]["reason"])

    def test_audit_chain_follows_hash_links_after_entity_reinitialization(self):
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "WARNING"},
            trigger_node_id="node-first",
            was_conflict=False,
            resolution_type="DIRECT",
        )
        self.db.initialize_entity("incident", {"status": "STABLE"}, 1)
        self.db.commit_state(
            "incident",
            expected_version=1,
            new_state={"status": "CRITICAL"},
            trigger_node_id="node-second",
            was_conflict=False,
            resolution_type="DIRECT",
        )

        result = self.db.verify_audit_chain("incident")
        self.assertTrue(result["valid"], result["failure"])
        self.assertEqual(result["entries_checked"], 2)

    def test_legacy_audit_history_migrates_and_remains_stable(self):
        legacy_path = os.path.join(self.test_dir, "legacy.db")
        with sqlite3.connect(legacy_path) as conn:
            conn.execute("""
                CREATE TABLE entities (
                    entity_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE audit_logs (
                    log_id TEXT PRIMARY KEY,
                    entity_id TEXT NOT NULL,
                    from_version INTEGER NOT NULL,
                    to_version INTEGER NOT NULL,
                    trigger_node_id TEXT NOT NULL,
                    was_conflict BOOLEAN NOT NULL,
                    resolution_type TEXT NOT NULL,
                    notes TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute(
                "INSERT INTO entities VALUES (?, ?, ?, ?, ?)",
                ("legacy", 3, '{"status":"WARNING"}', "2026-01-01", "2026-01-03"),
            )
            conn.executemany(
                """
                INSERT INTO audit_logs (
                    log_id, entity_id, from_version, to_version, trigger_node_id,
                    was_conflict, resolution_type, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    ("log-1", "legacy", 1, 2, "node-a", 0, "DIRECT", None, "2026-01-02"),
                    ("log-2", "legacy", 2, 3, "node-b", 0, "DIRECT", None, "2026-01-03"),
                ],
            )

        migrated = GlobalDatabase(legacy_path)
        first_result = migrated.verify_audit_chain("legacy")
        migrated_again = GlobalDatabase(legacy_path)
        second_result = migrated_again.verify_audit_chain("legacy")

        self.assertTrue(first_result["valid"])
        self.assertEqual(first_result, second_result)
        self.assertEqual(first_result["entries_checked"], 2)


if __name__ == "__main__":
    unittest.main()
