"""End-to-end integration tests for Agentic Edge State Synchronizer."""
import base64
import json
import os
import sqlite3
import unittest
from unittest.mock import patch
from starlette.testclient import TestClient
from server.app import app, db
from edge.simulator import EdgeDevice
from core.crdt import (
    assign_register_value,
    insert_replicated_list_element,
)
from core.models import (
    CrdtDot,
    CrdtFieldUpdate,
    MultiValueRegisterState,
    PatchDelta,
    ReplicatedListState,
    SyncPayload,
    SyncResponse,
)
from core.signatures import sign_delta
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
            "test_edge_signed.db",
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

    def test_opt_in_crdt_fields_converge_and_duplicate_delivery_is_idempotent(self):
        entity_id = "test_crdt_sync"
        initial_state = {
            "status": "STABLE",
            "logs": ["initial"],
            "comment": "unchanged",
        }
        db.initialize_entity(entity_id, initial_state, initial_version=1)

        configured = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={
                "fields": {
                    "logs": "ordered_list",
                    "status": "multi_value_register",
                }
            },
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        policy = configured.json()
        self.assertEqual(policy["policy_version"], 1)

        def make_payload(node_id, log_value, status_value):
            list_state = ReplicatedListState.model_validate(
                policy["states"]["logs"]["state"]
            )
            parent = list_state.elements[-1].dot
            list_state = insert_replicated_list_element(
                list_state,
                CrdtDot(replica_id=node_id, counter=1),
                log_value,
                after=parent,
            )
            register_state = MultiValueRegisterState.model_validate(
                policy["states"]["status"]["state"]
            )
            register_state = assign_register_value(
                register_state,
                CrdtDot(replica_id=node_id, counter=1),
                status_value,
            )
            delta = PatchDelta(
                entity_id=entity_id,
                baseline_version=1,
                state_snapshot={
                    "status": status_value,
                    "logs": ["initial", log_value],
                    "comment": "unchanged",
                },
                origin_node_id=node_id,
                crdt_updates={
                    "logs": CrdtFieldUpdate(
                        policy_version=policy["policy_version"],
                        kind="ordered_list",
                        state=list_state,
                    ),
                    "status": CrdtFieldUpdate(
                        policy_version=policy["policy_version"],
                        kind="multi_value_register",
                        state=register_state,
                    ),
                },
            )
            return SyncPayload(
                node_id=node_id,
                entity_id=entity_id,
                baseline_version=1,
                delta=delta,
            )

        beta_payload = make_payload("beta", "beta log", "BETA")
        beta_response = self.client.post(
            "/api/sync",
            json=beta_payload.model_dump(mode="json"),
        )
        self.assertEqual(beta_response.status_code, 200, beta_response.text)

        duplicate_response = self.client.post(
            "/api/sync",
            json=beta_payload.model_dump(mode="json"),
        )
        self.assertEqual(duplicate_response.status_code, 200, duplicate_response.text)
        self.assertEqual(duplicate_response.json(), beta_response.json())

        alpha_payload = make_payload("alpha", "alpha log", "ALPHA")
        alpha_response = self.client.post(
            "/api/sync",
            json=alpha_payload.model_dump(mode="json"),
        )
        self.assertEqual(alpha_response.status_code, 200, alpha_response.text)
        state = alpha_response.json()["current_state"]
        self.assertEqual(state["logs"], ["initial", "alpha log", "beta log"])
        self.assertEqual(state["status"], ["ALPHA", "BETA"])
        self.assertEqual(state["comment"], "unchanged")
        self.assertEqual(alpha_response.json()["new_version"], 3)

        persisted = self.client.get(f"/api/crdt-policy/{entity_id}")
        self.assertEqual(persisted.status_code, 200)
        self.assertEqual(
            len(persisted.json()["states"]["status"]["state"]["values"]),
            2,
        )

    def test_crdt_policy_rejects_fields_with_incompatible_existing_values(self):
        entity_id = "test_crdt_policy_validation"
        db.initialize_entity(entity_id, {"status": "STABLE"}, initial_version=1)

        response = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"status": "ordered_list"}},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(db.get_crdt_configuration(entity_id)["policy_version"], 0)

    def test_configured_field_cannot_be_changed_without_crdt_metadata(self):
        entity_id = "test_crdt_metadata_required"
        initial_state = {"logs": ["initial"]}
        db.initialize_entity(entity_id, initial_state, initial_version=1)
        configured = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"logs": "ordered_list"}},
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        delta = PatchDelta(
            entity_id=entity_id,
            baseline_version=1,
            operations=[
                {
                    "op": "append",
                    "path": "logs",
                    "value": "missing metadata",
                }
            ],
            state_snapshot={"logs": ["initial", "missing metadata"]},
            origin_node_id="node-a",
        )

        response = self.client.post(
            "/api/sync",
            json=SyncPayload(
                node_id="node-a",
                entity_id=entity_id,
                baseline_version=1,
                delta=delta,
            ).model_dump(mode="json"),
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(db.get_entity(entity_id)["version"], 1)
        self.assertEqual(db.get_entity(entity_id)["state"], initial_state)

    def test_crdt_policy_types_cannot_be_changed_or_removed(self):
        entity_id = "test_crdt_policy_immutable"
        db.initialize_entity(entity_id, {"logs": ["initial"]}, initial_version=1)
        initial_policy = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"logs": "ordered_list"}},
        )
        self.assertEqual(initial_policy.status_code, 200, initial_policy.text)

        changed = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"logs": "multi_value_register"}},
        )
        removed = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {}},
        )

        self.assertEqual(changed.status_code, 409)
        self.assertEqual(removed.status_code, 409)
        self.assertEqual(db.get_crdt_configuration(entity_id)["policy_version"], 1)

    def test_adding_a_crdt_field_versions_the_policy_and_rejects_stale_updates(self):
        entity_id = "test_crdt_policy_version"
        db.initialize_entity(
            entity_id,
            {"logs": [], "status": "STABLE"},
            initial_version=1,
        )
        first_policy = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"logs": "ordered_list"}},
        )
        self.assertEqual(first_policy.status_code, 200, first_policy.text)
        old_list_state = ReplicatedListState.model_validate(
            first_policy.json()["states"]["logs"]["state"]
        )
        old_list_state = insert_replicated_list_element(
            old_list_state,
            CrdtDot(replica_id="node-a", counter=1),
            "stale update",
        )

        updated_policy = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={
                "fields": {
                    "logs": "ordered_list",
                    "status": "multi_value_register",
                }
            },
        )
        self.assertEqual(updated_policy.status_code, 200, updated_policy.text)
        self.assertEqual(updated_policy.json()["policy_version"], 2)

        response = self.client.post(
            "/api/sync",
            json=SyncPayload(
                node_id="node-a",
                entity_id=entity_id,
                baseline_version=1,
                delta=PatchDelta(
                    entity_id=entity_id,
                    baseline_version=1,
                    state_snapshot={"logs": ["stale update"], "status": "STABLE"},
                    origin_node_id="node-a",
                    crdt_updates={
                        "logs": CrdtFieldUpdate(
                            policy_version=1,
                            kind="ordered_list",
                            state=old_list_state,
                        )
                    },
                ),
            ).model_dump(mode="json"),
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(db.get_entity(entity_id)["version"], 1)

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

    def test_signed_sync_rejects_missing_unknown_and_tampered_deltas(self):
        key = b"node-signing-key-with-at-least-32-bytes"
        registry = {
            "tablet_signed": {
                "active": "key-1",
                "keys": {
                    "key-1": base64.b64encode(key).decode("ascii"),
                },
            }
        }
        env = {
            "ENVIRONMENT": "development",
            "SYNC_REQUIRE_SIGNED_DELTAS": "true",
            "SYNC_NODE_KEYS": json.dumps(registry),
        }
        with patch.dict(os.environ, env):
            entity_id = "test_signed_sync"
            initial_state = {"status": "STABLE"}
            db.initialize_entity(entity_id, initial_state, initial_version=1)

            device = EdgeDevice(
                node_id="tablet_signed",
                db_path="test_edge_signed.db",
            )
            device.buffer.clear_all()
            device.load_initial_baseline(entity_id, 1, initial_state)
            delta = device.apply_action(
                entity_id=entity_id,
                mutator=lambda state: state.update(status="WARNING"),
            )
            self.assertIsNotNone(delta.signature)
            payload = {
                "sync_id": delta.delta_id,
                "node_id": device.node_id,
                "entity_id": entity_id,
                "baseline_version": delta.baseline_version,
                "delta": delta.model_dump(mode="json"),
            }

            accepted = self.client.post("/api/sync", json=payload)
            self.assertEqual(accepted.status_code, 200, accepted.text)

            tampered_delta = delta.model_copy(
                update={"state_snapshot": {"status": "CRITICAL"}}
            )
            tampered = dict(payload)
            tampered["delta"] = tampered_delta.model_dump(mode="json")
            rejected_tampering = self.client.post("/api/sync", json=tampered)
            self.assertEqual(rejected_tampering.status_code, 403)
            self.assertEqual(db.get_entity(entity_id)["version"], 2)

            unsigned_entity = "test_unsigned_sync"
            db.initialize_entity(unsigned_entity, initial_state, initial_version=1)
            unsigned_delta = PatchDelta(
                entity_id=unsigned_entity,
                baseline_version=1,
                state_snapshot={"status": "WARNING"},
                origin_node_id="tablet_signed",
            )
            unsigned = self.client.post(
                "/api/sync",
                json={
                    "sync_id": unsigned_delta.delta_id,
                    "node_id": "tablet_signed",
                    "entity_id": unsigned_entity,
                    "baseline_version": 1,
                    "delta": unsigned_delta.model_dump(mode="json"),
                },
            )
            self.assertEqual(unsigned.status_code, 401)
            self.assertEqual(db.get_entity(unsigned_entity)["version"], 1)

            unknown_node_delta = sign_delta(
                PatchDelta(
                    entity_id="test_unknown_node",
                    baseline_version=1,
                    state_snapshot={"status": "WARNING"},
                    origin_node_id="unregistered-node",
                ),
                key,
                "unregistered-node",
                "key-1",
            )
            unknown_node = self.client.post(
                "/api/sync",
                json={
                    "sync_id": unknown_node_delta.delta_id,
                    "node_id": "unregistered-node",
                    "entity_id": "test_unknown_node",
                    "baseline_version": 1,
                    "delta": unknown_node_delta.model_dump(mode="json"),
                },
            )
            self.assertEqual(unknown_node.status_code, 403)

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
