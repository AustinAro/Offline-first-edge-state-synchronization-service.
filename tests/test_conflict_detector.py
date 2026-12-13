"""Unit tests for State Conflict Detector."""
import unittest
from pydantic import ValidationError
from core.models import PatchDelta, PatchOperation, SyncPayload
from server.conflict_detector import ConflictDetector


class TestConflictDetector(unittest.TestCase):

    def test_sync_payload_rejects_mismatched_identity_fields(self):
        with self.assertRaises(ValidationError):
            SyncPayload(
                node_id="node_1",
                entity_id="inc_1",
                baseline_version=2,
                delta=PatchDelta(
                    entity_id="different_incident",
                    baseline_version=2,
                    operations=[],
                    origin_node_id="node_1",
                ),
            )

    def test_conflict_detector_clean_match(self):
        payload = SyncPayload(
            node_id="node_1",
            entity_id="inc_1",
            baseline_version=2,
            delta=PatchDelta(
                entity_id="inc_1",
                baseline_version=2,
                operations=[PatchOperation(op="replace", path="status", value="active")],
                origin_node_id="node_1"
            )
        )

        server_record = {
            "version": 2,
            "state": {"status": "pending"}
        }

        report = ConflictDetector.evaluate(payload, server_record)
        self.assertFalse(report.conflict_detected)
        self.assertEqual(len(report.conflicting_fields), 0)

    def test_conflict_detector_version_divergence(self):
        payload = SyncPayload(
            node_id="node_2",
            entity_id="inc_1",
            baseline_version=1,  # Edge branched from v1
            delta=PatchDelta(
                entity_id="inc_1",
                baseline_version=1,
                operations=[PatchOperation(op="replace", path="triage.urgency", value="CRITICAL")],
                state_snapshot={"triage": {"urgency": "CRITICAL"}},
                origin_node_id="node_2"
            )
        )

        server_record = {
            "version": 3,  # Server moved to v3
            "state": {"triage": {"urgency": "ROUTINE"}}
        }

        report = ConflictDetector.evaluate(payload, server_record)
        self.assertTrue(report.conflict_detected)
        self.assertEqual(report.server_version, 3)
        self.assertEqual(report.edge_baseline_version, 1)
        self.assertIn("triage.urgency", report.conflicting_fields)


if __name__ == "__main__":
    unittest.main()
