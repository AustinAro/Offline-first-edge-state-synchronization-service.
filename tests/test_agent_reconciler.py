"""Unit tests for Antigravity Agentic Semantic Reconciliation."""
import unittest
from server.agent_reconciler import (
    HeuristicAgentEngine,
    resolve_conflict_with_agent,
    validate_reconciliation_state,
)


class TestAgentReconciler(unittest.IsolatedAsyncioTestCase):

    def test_reconciliation_validation_rejects_negative_inventory(self):
        baseline = {"inventory": {"bandage": 100}}
        server = {"inventory": {"bandage": 120}}
        edge = {"inventory": {"bandage": 80}}

        with self.assertRaises(ValueError):
            validate_reconciliation_state(
                {"inventory": {"bandage": -1}},
                baseline,
                server,
                edge,
            )

    def test_reconciliation_validation_rejects_removed_fields(self):
        baseline = {"status": "STABLE", "triage": {"urgency": "STABLE"}}
        server = dict(baseline)
        edge = dict(baseline)

        with self.assertRaises(ValueError):
            validate_reconciliation_state(
                {"status": "STABLE"},
                baseline,
                server,
                edge,
            )

    def test_reconciliation_validation_rejects_removed_nested_fields(self):
        baseline = {"triage": {"urgency": "STABLE", "patient_id": "P-1"}}
        server = dict(baseline)
        edge = dict(baseline)

        with self.assertRaises(ValueError):
            validate_reconciliation_state(
                {"triage": {"urgency": "CRITICAL"}},
                baseline,
                server,
                edge,
            )

    def test_triage_priority_escalation(self):
        server_state = {
            "triage": {"urgency": "ROUTINE", "patient_id": "P-100"},
            "inventory": {"painkiller": 100}
        }
        edge_state = {
            "triage": {"urgency": "CRITICAL", "patient_id": "P-100"},
            "inventory": {"painkiller": 50}
        }

        result = HeuristicAgentEngine.reconcile(server_state, edge_state)
        self.assertTrue(result.success)
        # Emergency priority: CRITICAL overrides ROUTINE
        self.assertEqual(result.merged_state["triage"]["urgency"], "CRITICAL")
        # Inventory conservation: decremented count preserved
        self.assertEqual(result.merged_state["inventory"]["painkiller"], 50)
        self.assertIn("configured severity priority", result.applied_rules)

    def test_configured_rules_cover_custom_fields(self):
        from server.agent_reconciler import ReconciliationPolicy

        policy = ReconciliationPolicy(
            inventory_paths=(),
            numeric_paths=("stock.available",),
            severity_paths=("health",),
            severity_order=("OK", "DEGRADED", "FAILED"),
            append_paths=("history",),
        )
        result = HeuristicAgentEngine.reconcile(
            baseline={"stock": {"available": 10}, "health": "OK", "history": []},
            server_state={
                "stock": {"available": 8},
                "health": "OK",
                "history": ["server-entry"],
            },
            edge_state={
                "stock": {"available": 7},
                "health": "FAILED",
                "history": ["edge-entry"],
            },
            policy=policy,
        )
        self.assertEqual(result.merged_state["stock"]["available"], 5)
        self.assertEqual(result.merged_state["health"], "FAILED")
        self.assertEqual(
            result.merged_state["history"],
            ["server-entry", "edge-entry"],
        )

    def test_medical_and_supply_logs_union_and_deduplication(self):
        server_state = {
            "medical_logs": [
                {"timestamp": "2026-08-31T09:00:00Z", "notes": "Initial intake"}
            ]
        }
        edge_state = {
            "medical_logs": [
                {"timestamp": "2026-08-31T09:00:00Z", "notes": "Initial intake"},
                {"timestamp": "2026-08-31T09:30:00Z", "notes": "Administered 50mg"}
            ]
        }

        result = HeuristicAgentEngine.reconcile(server_state, edge_state)
        self.assertEqual(len(result.merged_state["medical_logs"]), 2)
        self.assertEqual(result.merged_state["medical_logs"][1]["notes"], "Administered 50mg")

    async def test_async_resolve_conflict_with_agent(self):
        server_state = {"inventory": {"bandage": 100}, "triage": {"urgency": "LOW"}}
        edge_state = {"inventory": {"bandage": 80}, "triage": {"urgency": "URGENT"}}

        result = await resolve_conflict_with_agent(server_state, edge_state)
        self.assertTrue(result.success)
        self.assertEqual(result.merged_state["triage"]["urgency"], "URGENT")
        self.assertEqual(result.merged_state["inventory"]["bandage"], 80)


if __name__ == "__main__":
    unittest.main()
