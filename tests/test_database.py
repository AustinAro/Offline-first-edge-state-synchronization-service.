import os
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


if __name__ == "__main__":
    unittest.main()
