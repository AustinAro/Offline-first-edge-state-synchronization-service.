"""Unit tests for Differential Diff Engine."""
import unittest
from core.diff_engine import DiffEngine


class TestDiffEngine(unittest.TestCase):

    def test_diff_engine_detects_scalar_and_nested_changes(self):
        base = {
            "status": "active",
            "triage": {"urgency": "ROUTINE", "patient_id": "P-1"}
        }
        curr = {
            "status": "dispatched",
            "triage": {"urgency": "CRITICAL", "patient_id": "P-1"}
        }

        delta = DiffEngine.compute_delta(
            entity_id="test_1",
            baseline_version=1,
            baseline_state=base,
            current_state=curr,
            origin_node_id="node_a"
        )

        self.assertEqual(delta.baseline_version, 1)
        self.assertEqual(len(delta.operations), 2)

        reconstructed = DiffEngine.apply_patch(base, delta.operations)
        self.assertEqual(reconstructed, curr)

    def test_diff_engine_numeric_increment_operation(self):
        base = {"inventory": {"bandages": 100, "painkiller": 50}}
        curr = {"inventory": {"bandages": 120, "painkiller": 25}}

        delta = DiffEngine.compute_delta(
            entity_id="inv_test",
            baseline_version=2,
            baseline_state=base,
            current_state=curr,
            origin_node_id="node_b"
        )

        ops_by_path = {op.path: op for op in delta.operations}
        self.assertIn("inventory.bandages", ops_by_path)
        self.assertEqual(ops_by_path["inventory.bandages"].op, "increment")
        self.assertEqual(ops_by_path["inventory.bandages"].value, 20)

        self.assertIn("inventory.painkiller", ops_by_path)
        self.assertEqual(ops_by_path["inventory.painkiller"].op, "increment")
        self.assertEqual(ops_by_path["inventory.painkiller"].value, -25)

        applied = DiffEngine.apply_patch(base, delta.operations)
        self.assertEqual(applied, curr)

    def test_diff_engine_list_append(self):
        base = {"logs": [{"id": 1, "note": "initial"}]}
        curr = {"logs": [{"id": 1, "note": "initial"}, {"id": 2, "note": "second"}]}

        delta = DiffEngine.compute_delta(
            entity_id="log_test",
            baseline_version=1,
            baseline_state=base,
            current_state=curr,
            origin_node_id="node_c"
        )

        self.assertEqual(len(delta.operations), 1)
        self.assertEqual(delta.operations[0].op, "append")
        self.assertEqual(delta.operations[0].value, {"id": 2, "note": "second"})

        applied = DiffEngine.apply_patch(base, delta.operations)
        self.assertEqual(applied, curr)


if __name__ == "__main__":
    unittest.main()
