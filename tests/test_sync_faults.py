"""Deterministic integration fault matrix for offline synchronization."""

import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from core.crdt import insert_replicated_list_element
from core.models import (
    CrdtDot,
    CrdtFieldUpdate,
    PatchDelta,
    ReplicatedListState,
    SyncResponse,
)
from edge.simulator import EdgeDevice
from server.app import app, db
from transport.client import NetworkDroppedException


class ScriptedFaultTransport:
    """Test transport that injects repeatable faults without real network timing."""

    def __init__(self, client, actions=()):
        self.client = client
        self.actions = list(actions)
        self.calls = []
        self.delay_seconds = 3.0

    def push_sync_payload(self, payload):
        action = self.actions.pop(0) if self.actions else "deliver"
        self.calls.append(action)
        if action == "offline":
            raise NetworkDroppedException("Scripted link outage.")
        if action.startswith("delayed_"):
            time.sleep(self.delay_seconds)

        response = self.client.post(
            "/api/sync",
            json=payload.model_dump(mode="json"),
        )
        response.raise_for_status()

        if action in {"commit_then_drop", "delayed_commit_then_drop"}:
            raise NetworkDroppedException(
                "Scripted response loss after server commit."
            )
        if action in {"duplicate", "delayed_duplicate"}:
            duplicate = self.client.post(
                "/api/sync",
                json=payload.model_dump(mode="json"),
            )
            duplicate.raise_for_status()
            if duplicate.json() != response.json():
                raise AssertionError("Duplicate delivery returned a different result")

        return SyncResponse.model_validate(response.json())


class TestSyncFaultMatrix(unittest.TestCase):
    def setUp(self):
        db.clear_all()
        self.client = TestClient(app)
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @staticmethod
    def make_device(node_id, db_path, client, actions):
        device = EdgeDevice(node_id=node_id, db_path=db_path)
        device.worker.transport = ScriptedFaultTransport(client, actions)
        return device

    @staticmethod
    def make_retryable(buffer, delta_id):
        with sqlite3.connect(buffer.db_path) as conn:
            conn.execute(
                """
                UPDATE offline_queue
                SET next_retry_at = NULL
                WHERE delta_id = ?
                """,
                (delta_id,),
            )

    def test_loss_latency_duplicates_and_dead_letter_preserve_state_invariants(self):
        entity_id = "fault-matrix-single-node"
        initial_state = {"status": "STABLE"}
        db.initialize_entity(entity_id, initial_state, initial_version=1)
        device = self.make_device(
            "fault-node",
            os.path.join(self.test_dir, "fault-node.db"),
            self.client,
            ["offline", "commit_then_drop", "delayed_duplicate", "offline", "offline"],
        )
        device.load_initial_baseline(entity_id, 1, initial_state)
        first_delta = device.apply_action(
            entity_id,
            lambda state: state.update(status="WARNING"),
        )

        self.assertEqual(device.worker.sync_step(), 0)
        self.assertEqual(db.get_entity(entity_id)["version"], 1)
        self.assertEqual(device.buffer.get_queue_stats()["FAILED"], 1)

        self.make_retryable(device.buffer, first_delta.delta_id)
        self.assertEqual(device.worker.sync_step(), 0)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)

        self.make_retryable(device.buffer, first_delta.delta_id)
        with patch("tests.test_sync_faults.time.sleep") as sleep:
            self.assertEqual(device.worker.sync_step(), 1)
        sleep.assert_called_once_with(3.0)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)
        self.assertEqual(db.get_entity(entity_id)["state"]["status"], "WARNING")
        self.assertEqual(device.buffer.get_queue_stats()["SYNCED"], 1)
        self.assertEqual(len(db.list_audit_logs(entity_id)), 1)

        second_delta = device.apply_action(
            entity_id,
            lambda state: state.update(status="CRITICAL"),
        )
        with sqlite3.connect(device.buffer.db_path) as conn:
            conn.execute(
                "UPDATE offline_queue SET max_retry_count = 2 WHERE delta_id = ?",
                (second_delta.delta_id,),
            )

        self.assertEqual(device.worker.sync_step(), 0)
        self.make_retryable(device.buffer, second_delta.delta_id)
        self.assertEqual(device.worker.sync_step(), 0)
        self.assertEqual(device.buffer.get_queue_stats()["DEAD_LETTER"], 1)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)
        self.assertEqual(db.get_entity(entity_id)["state"]["status"], "WARNING")

    def test_two_nodes_reconnect_in_reverse_order_and_converge(self):
        entity_id = "fault-matrix-crdt"
        initial_state = {"events": []}
        db.initialize_entity(entity_id, initial_state, initial_version=1)
        policy_response = self.client.put(
            f"/api/crdt-policy/{entity_id}",
            json={"fields": {"events": "ordered_list"}},
        )
        self.assertEqual(policy_response.status_code, 200, policy_response.text)
        policy = policy_response.json()
        base_state = ReplicatedListState.model_validate(
            policy["states"]["events"]["state"]
        )

        devices = {}
        for node_id, actions in (
            ("node-a", ["offline", "deliver"]),
            ("node-b", ["commit_then_drop", "delayed_duplicate"]),
        ):
            device = self.make_device(
                node_id,
                os.path.join(self.test_dir, f"{node_id}.db"),
                self.client,
                actions,
            )
            device.load_initial_baseline(entity_id, 1, initial_state)
            node_state = insert_replicated_list_element(
                base_state,
                CrdtDot(replica_id=node_id, counter=1),
                node_id,
            )
            device.apply_action(
                entity_id,
                lambda state, node_id=node_id: state["events"].append(node_id),
                crdt_updates={
                    "events": CrdtFieldUpdate(
                        policy_version=policy["policy_version"],
                        kind="ordered_list",
                        state=node_state,
                    )
                },
            )
            devices[node_id] = device

        node_a = devices["node-a"]
        node_b = devices["node-b"]
        node_a_delta = node_a.buffer.get_pending_items()[0]["delta"]
        self.assertEqual(node_a.worker.sync_step(), 0)
        self.assertEqual(db.get_entity(entity_id)["version"], 1)

        node_b_delta = node_b.buffer.get_pending_items()[0]["delta"]
        self.assertEqual(node_b.worker.sync_step(), 0)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)
        self.make_retryable(node_b.buffer, node_b_delta.delta_id)
        with patch("tests.test_sync_faults.time.sleep") as sleep:
            self.assertEqual(node_b.worker.sync_step(), 1)
        sleep.assert_called_once_with(3.0)
        self.assertEqual(db.get_entity(entity_id)["version"], 2)

        self.make_retryable(node_a.buffer, node_a_delta.delta_id)
        self.assertEqual(node_a.worker.sync_step(), 1)
        server_record = db.get_entity(entity_id)
        self.assertEqual(server_record["version"], 3)
        self.assertEqual(server_record["state"]["events"], ["node-a", "node-b"])
        self.assertEqual(node_a.buffer.get_queue_stats()["SYNCED"], 1)
        self.assertEqual(node_b.buffer.get_queue_stats()["SYNCED"], 1)
        self.assertTrue(db.verify_audit_chain(entity_id)["valid"])

        node_b.buffer.set_baseline(
            entity_id,
            server_record["version"],
            server_record["state"],
        )
        self.assertEqual(
            node_a.buffer.get_baseline(entity_id),
            node_b.buffer.get_baseline(entity_id),
        )


if __name__ == "__main__":
    unittest.main()
