"""End-to-end integration tests for Agentic Edge State Synchronizer."""
import os
import sqlite3
import unittest
from starlette.testclient import TestClient
from server.app import app, db
from edge.simulator import EdgeDevice
from core.models import SyncResponse
from transport.client import NetworkDroppedException


class CommitThenLoseResponseTransport:
    def __init__(self, client):
        self.client = client
        self.calls = 0

    def push_sync_payload(self, payload):
        self.calls += 1
        response = self.client.post("/api/sync", json=payload.model_dump(mode="json"))
        response.raise_for_status()
        if self.calls == 1:
            raise NetworkDroppedException("Simulated response loss after server commit.")
        return SyncResponse.model_validate(response.json())


class TestE2ESync(unittest.TestCase):

    def setUp(self):
        db.clear_all()
        self.client = TestClient(app)

    def tearDown(self):
        for f in [
            "test_edge_clean.db",
            "test_edge_conflict.db",
            "test_edge_recovery.db",
            "test_edge_node_a.db",
            "test_edge_node_b.db",
        ]:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass

    def test_worker_retries_lost_response_without_duplicate_commit(self):
        entity_id = "test_lost_response"
        initial_state = {"status": "STABLE"}
        db.initialize_entity(entity_id, initial_state, initial_version=1)

        device = EdgeDevice(node_id="tablet_recovery", db_path="test_edge_recovery.db")
        device.buffer.clear_all()
        device.load_initial_baseline(entity_id, 1, initial_state)
        delta = device.apply_action(
            entity_id=entity_id,
            mutator=lambda state: state.update(status="WARNING"),
            intent_summary="Escalated status",
        )
        transport = CommitThenLoseResponseTransport(self.client)
        device.worker.transport = transport

        self.assertEqual(device.worker.sync_step(), 0)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)
        self.assertEqual(device.buffer.get_queue_stats()["FAILED"], 1)

        with sqlite3.connect(device.buffer.db_path) as conn:
            conn.execute(
                "UPDATE offline_queue SET next_retry_at = NULL WHERE delta_id = ?",
                (delta.delta_id,),
            )

        self.assertEqual(device.worker.sync_step(), 1)
        self.assertEqual(transport.calls, 2)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)
        self.assertEqual(device.buffer.get_queue_stats()["SYNCED"], 1)

    def test_clean_sync_flow(self):
        entity_id = "test_incident_clean"
        initial_state = {
            "status": "STABLE",
            "supplies": 50,
            "inventory": {"supplies": 50}
        }
        db.initialize_entity(entity_id, initial_state, initial_version=1)

        device = EdgeDevice(node_id="tablet_01", db_path="test_edge_clean.db")
        device.buffer.clear_all()
        device.load_initial_baseline(entity_id, 1, initial_state)

        # Edge modifies state locally
        device.apply_action(
            entity_id=entity_id,
            mutator=lambda s: s["inventory"].__setitem__("supplies", 45),
            intent_summary="Used 5 units of supplies"
        )

        pending = device.buffer.get_pending_items()
        self.assertEqual(len(pending), 1)

        # Send payload to server
        res = self.client.post("/api/sync", json={
            "node_id": device.node_id,
            "entity_id": entity_id,
            "baseline_version": pending[0]["baseline_version"],
            "delta": pending[0]["delta"].model_dump()
        })

        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "COMMITTED_DIRECT")
        self.assertFalse(data["conflict_detected"])
        self.assertEqual(data["new_version"], 2)
        self.assertEqual(data["current_state"]["inventory"]["supplies"], 45)

    def test_conflict_trigger_agent_resolution(self):
        entity_id = "test_incident_conflict"
        initial_state = {
            "status": "STABLE",
            "supplies": 100,
            "triage": {"urgency": "STABLE", "patient_id": "P-99"},
            "inventory": {"painkiller_50mg": 100}
        }
        db.initialize_entity(entity_id, initial_state, initial_version=1)

        device = EdgeDevice(node_id="tablet_medic", db_path="test_edge_conflict.db")
        device.buffer.clear_all()
        device.load_initial_baseline(entity_id, 1, initial_state)

        # Server is concurrently modified by HQ to v2 (HQ restocks painkiller +20)
        server_v2_state = {
            "status": "STABLE",
            "supplies": 100,
            "triage": {"urgency": "STABLE", "patient_id": "P-99"},
            "inventory": {"painkiller_50mg": 120}
        }
        db.commit_state(
            entity_id=entity_id,
            expected_version=1,
            new_state=server_v2_state,
            trigger_node_id="hq_node",
            was_conflict=False,
            resolution_type="HQ_UPDATE"
        )

        # Edge goes offline and applies emergency critical triage & medication (-50mg)
        delta = device.log_medical_treatment(
            entity_id=entity_id,
            patient_id="P-99",
            medication="painkiller_50mg",
            dosage_mg=50,
            triage_level="CRITICAL",
            doctor_or_medic="Medic_01"
        )

        pending = device.buffer.get_pending_items()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["baseline_version"], 1)

        # Send payload to server -> Should trigger Antigravity Agent
        res = self.client.post("/api/sync", json={
            "node_id": device.node_id,
            "entity_id": entity_id,
            "baseline_version": pending[0]["baseline_version"],
            "delta": pending[0]["delta"].model_dump()
        })

        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "MERGED_VIA_AGENT")
        self.assertTrue(data["conflict_detected"])
        self.assertEqual(data["new_version"], 3)
        # Rule 2: Critical care urgency wins
        self.assertEqual(data["current_state"]["triage"]["urgency"], "CRITICAL")
        # Rule 1: Inventory arithmetic deduction from baseline (100 base + 20 HQ - 50 Medic = 70)
        self.assertEqual(data["current_state"]["inventory"]["painkiller_50mg"], 70)

    def test_two_offline_nodes_converge_after_reconnect(self):
        entity_id = "test_multi_node_recovery"
        initial_state = {
            "status": "STABLE",
            "inventory": {"bandage": 100},
            "medical_logs": [],
            "supply_logs": [],
        }
        db.initialize_entity(entity_id, initial_state, initial_version=1)

        node_a = EdgeDevice(node_id="tablet_a", db_path="test_edge_node_a.db")
        node_b = EdgeDevice(node_id="tablet_b", db_path="test_edge_node_b.db")
        for node in (node_a, node_b):
            node.buffer.clear_all()
            node.load_initial_baseline(entity_id, 1, initial_state)

        delta_a = node_a.log_medical_treatment(
            entity_id=entity_id,
            patient_id="P-100",
            medication="bandage",
            dosage_mg=10,
            triage_level="CRITICAL",
            doctor_or_medic="Medic_A",
        )
        delta_b = node_b.log_inventory_restock(
            entity_id=entity_id,
            item_name="bandage",
            quantity=20,
            officer="Supply_B",
        )

        for node, delta in ((node_a, delta_a), (node_b, delta_b)):
            response = self.client.post(
                "/api/sync",
                json={
                    "sync_id": delta.delta_id,
                    "node_id": node.node_id,
                    "entity_id": entity_id,
                    "baseline_version": delta.baseline_version,
                    "delta": delta.model_dump(mode="json"),
                },
            )
            self.assertEqual(response.status_code, 200, response.text)

        merged = db.get_entity(entity_id)
        self.assertEqual(merged["version"], 3)
        self.assertEqual(merged["state"]["inventory"]["bandage"], 110)
        self.assertEqual(merged["state"]["triage"]["urgency"], "CRITICAL")
        self.assertEqual(len(db.list_audit_logs(entity_id=entity_id)), 2)

        duplicate = self.client.post(
            "/api/sync",
            json={
                "sync_id": delta_a.delta_id,
                "node_id": node_a.node_id,
                "entity_id": entity_id,
                "baseline_version": delta_a.baseline_version,
                "delta": delta_a.model_dump(mode="json"),
            },
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(db.get_entity(entity_id)["version"], 3)

    def test_duplicate_sync_request_is_idempotent(self):
        entity_id = "test_idempotent"
        db.initialize_entity(entity_id, {"status": "STABLE"}, initial_version=1)

        payload = {
            "sync_id": "fixed-sync-id",
            "node_id": "node_1",
            "entity_id": entity_id,
            "baseline_version": 1,
            "delta": {
                "entity_id": entity_id,
                "baseline_version": 1,
                "operations": [],
                "state_snapshot": {"status": "WARNING"},
                "origin_node_id": "node_1"
            }
        }

        first = self.client.post("/api/sync", json=payload)
        second = self.client.post("/api/sync", json=payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(db.get_entity(entity_id)["version"], 2)

    def test_reused_sync_id_with_different_payload_is_rejected(self):
        payload = {
            "sync_id": "reused-sync-id",
            "node_id": "node_1",
            "entity_id": "test_reused",
            "baseline_version": 1,
            "delta": {
                "entity_id": "test_reused",
                "baseline_version": 1,
                "operations": [],
                "state_snapshot": {"status": "WARNING"},
                "origin_node_id": "node_1",
            },
        }
        first = self.client.post("/api/sync", json=payload)
        payload["delta"]["state_snapshot"] = {"status": "CRITICAL"}
        second = self.client.post("/api/sync", json=payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)


if __name__ == "__main__":
    unittest.main()
