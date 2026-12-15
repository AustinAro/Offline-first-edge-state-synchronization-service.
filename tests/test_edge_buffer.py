"""Unit tests for SQLite Edge Buffer Queue."""
import os
import sqlite3
import shutil
import tempfile
import unittest
from unittest.mock import patch
from core.crdt import insert_replicated_list_element
from core.models import (
    CrdtDot,
    CrdtFieldUpdate,
    PatchDelta,
    PatchOperation,
    ReplicatedListState,
)
from edge.buffer import EdgeBuffer
from edge.simulator import EdgeDevice
from edge.worker import (
    DispatchBudget,
    SyncContext,
    SyncDispatchPolicy,
    SyncWorker,
)
from core.models import SyncResponse
from core.diff_engine import DiffEngine
from core.signatures import verify_delta_signature
from transport.client import NetworkDroppedException, TransportClient


class TestTransportFaultSimulation(unittest.TestCase):

    @staticmethod
    def outcomes(seed):
        client = TransportClient(drop_probability=0.5, random_seed=seed)
        outcomes = []
        for _ in range(12):
            try:
                client._simulate_network_conditions()
                outcomes.append(False)
            except NetworkDroppedException:
                outcomes.append(True)
        return outcomes

    def test_seed_reproduces_packet_drop_sequence(self):
        self.assertEqual(self.outcomes(17), self.outcomes(17))

    def test_seed_reproduces_bounded_jitter(self):
        client = TransportClient(
            simulated_latency_sec=0.5,
            simulated_jitter_sec=0.25,
            random_seed=17,
        )
        with patch("transport.client.time.sleep") as sleep:
            for _ in range(5):
                client._simulate_network_conditions()

        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertEqual(len(delays), 5)
        self.assertTrue(all(0.25 <= delay <= 0.75 for delay in delays))

    def test_default_transport_has_no_simulated_delay_or_loss(self):
        with patch("transport.client.time.sleep") as sleep:
            TransportClient()._simulate_network_conditions()
        sleep.assert_not_called()

    def test_invalid_fault_parameters_are_rejected(self):
        for probability in (-0.1, 1.1):
            with self.subTest(probability=probability):
                with self.assertRaises(ValueError):
                    TransportClient(drop_probability=probability)

        for timing in (-0.1,):
            with self.subTest(timing=timing):
                with self.assertRaises(ValueError):
                    TransportClient(simulated_latency_sec=timing)
                with self.assertRaises(ValueError):
                    TransportClient(simulated_jitter_sec=timing)


class TestSyncDispatchPolicy(unittest.TestCase):
    def setUp(self):
        self.policy = SyncDispatchPolicy()

    def test_missing_and_normal_context_preserve_default_batch(self):
        self.assertEqual(self.policy.decide(None), DispatchBudget(batch_size=5))
        self.assertEqual(
            self.policy.decide(SyncContext(network_class="unmetered")),
            DispatchBudget(batch_size=5),
        )

    def test_low_bandwidth_and_constrained_network_bound_dispatch(self):
        low_bandwidth = self.policy.decide(
            SyncContext(
                network_class="unmetered",
                estimated_bandwidth_bps=128_000,
            )
        )
        constrained = self.policy.decide(
            SyncContext(network_class="constrained")
        )

        self.assertEqual(low_bandwidth, DispatchBudget(1, 64 * 1024))
        self.assertEqual(constrained, DispatchBudget(2, 256 * 1024))

    def test_low_battery_limits_batch_unless_charging(self):
        low_battery = self.policy.decide(
            SyncContext(
                network_class="unmetered",
                battery_percentage=10,
                is_charging=False,
            )
        )
        charging = self.policy.decide(
            SyncContext(
                network_class="unmetered",
                battery_percentage=10,
                is_charging=True,
            )
        )

        self.assertEqual(low_battery, DispatchBudget(1, 128 * 1024))
        self.assertEqual(charging, DispatchBudget(5))

    def test_offline_context_disables_dispatch(self):
        self.assertEqual(
            self.policy.decide(SyncContext(network_class="offline")),
            DispatchBudget(batch_size=0),
        )

    def test_invalid_context_and_budget_are_rejected(self):
        with self.assertRaises(ValueError):
            SyncContext(battery_percentage=101)
        with self.assertRaises(ValueError):
            SyncContext(estimated_bandwidth_bps=0)
        with self.assertRaises(ValueError):
            SyncContext(network_class="satellite")
        with self.assertRaises(ValueError):
            DispatchBudget(batch_size=-1)


class TestEdgeBuffer(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_buffer.db")
        self.buffer = EdgeBuffer(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_sqlite_queue_uses_durable_wal_settings(self):
        with self.buffer._get_connection() as conn:
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            synchronous = conn.execute("PRAGMA synchronous").fetchone()[0]
            busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]

        self.assertEqual(journal_mode.lower(), "wal")
        self.assertEqual(synchronous, 2)
        self.assertEqual(busy_timeout, 5000)

    def test_buffer_enqueue_and_retrieve_pending(self):
        delta = PatchDelta(
            entity_id="incident_1",
            baseline_version=1,
            operations=[PatchOperation(op="replace", path="status", value="active")],
            origin_node_id="test_node"
        )

        q_id = self.buffer.enqueue_delta(delta)
        self.assertGreater(q_id, 0)

        pending = self.buffer.get_pending_items()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["delta_id"], delta.delta_id)
        self.assertEqual(pending[0]["baseline_version"], 1)

    def test_buffer_status_lifecycle(self):
        delta = PatchDelta(
            entity_id="incident_2",
            baseline_version=1,
            operations=[],
            origin_node_id="test_node"
        )

        q_id = self.buffer.enqueue_delta(delta)

        # In flight
        self.buffer.mark_in_flight(q_id)
        self.assertEqual(len(self.buffer.get_pending_items()), 0)

        # Failed (becomes pending again on next retry)
        self.buffer.mark_failed(q_id, "Network timeout")
        stats = self.buffer.get_queue_stats()
        self.assertEqual(stats["FAILED"], 1)

        # Synced
        self.buffer.mark_synced(q_id)
        self.assertEqual(len(self.buffer.get_pending_items()), 0)

    def test_buffer_baseline_cache(self):
        self.buffer.set_baseline("entity_a", 5, {"count": 42})
        cached = self.buffer.get_baseline("entity_a")

        self.assertIsNotNone(cached)
        self.assertEqual(cached["version"], 5)
        self.assertEqual(cached["state"]["count"], 42)

    def test_priority_queue_and_stale_inflight_recovery(self):
        low = PatchDelta(
            entity_id="low",
            baseline_version=1,
            operations=[],
            origin_node_id="test_node",
            priority=10
        )
        critical = PatchDelta(
            entity_id="critical",
            baseline_version=1,
            operations=[],
            origin_node_id="test_node",
            priority=90
        )
        low_id = self.buffer.enqueue_delta(low)
        critical_id = self.buffer.enqueue_delta(critical)

        pending = self.buffer.get_pending_items(limit=2)
        self.assertEqual(pending[0]["entity_id"], "critical")

        self.buffer.mark_in_flight(critical_id)
        recovered = EdgeBuffer(db_path=self.db_path)
        recovered_items = recovered.get_pending_items(limit=2)
        self.assertTrue(any(item["entity_id"] == "critical" for item in recovered_items))

    def test_payload_budget_preserves_priority_and_selects_only_fitting_items(self):
        first = PatchDelta(
            entity_id="first",
            baseline_version=1,
            state_snapshot={"text": "a" * 20},
            origin_node_id="test_node",
            priority=90,
        )
        second = PatchDelta(
            entity_id="second",
            baseline_version=1,
            state_snapshot={"text": "b" * 20},
            origin_node_id="test_node",
            priority=80,
        )
        self.buffer.enqueue_delta(first)
        self.buffer.enqueue_delta(second)
        budget = len(first.model_dump_json().encode("utf-8"))

        pending = self.buffer.get_pending_items(
            limit=5,
            max_payload_bytes=budget,
        )

        self.assertEqual([item["delta_id"] for item in pending], [first.delta_id])
        self.assertFalse(pending[0]["exceeds_payload_budget"])
        self.assertLessEqual(pending[0]["payload_bytes"], budget)

    def test_oversized_high_priority_item_is_dispatched_alone(self):
        oversized = PatchDelta(
            entity_id="oversized",
            baseline_version=1,
            state_snapshot={"text": "x" * 500},
            origin_node_id="test_node",
            priority=100,
        )
        following = PatchDelta(
            entity_id="following",
            baseline_version=1,
            state_snapshot={"text": "small"},
            origin_node_id="test_node",
            priority=90,
        )
        self.buffer.enqueue_delta(oversized)
        self.buffer.enqueue_delta(following)

        pending = self.buffer.get_pending_items(
            limit=5,
            max_payload_bytes=64,
        )

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["delta_id"], oversized.delta_id)
        self.assertTrue(pending[0]["exceeds_payload_budget"])

    def test_retention_dry_run_and_execution_preserve_unsynced_records(self):
        queue_ids = {}
        for status in ("synced", "pending", "in_flight", "failed", "dead_letter"):
            delta = PatchDelta(
                entity_id=status,
                baseline_version=1,
                state_snapshot={"status": status},
                origin_node_id="test_node",
            )
            queue_ids[status] = self.buffer.enqueue_delta(delta)
            self.buffer.set_baseline(status, 1, {"status": status})

        self.buffer.mark_synced(queue_ids["synced"])
        self.buffer.mark_in_flight(queue_ids["in_flight"])
        self.buffer.mark_failed(queue_ids["failed"], "retry later")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE offline_queue SET max_retry_count = 1 WHERE queue_id = ?",
                (queue_ids["dead_letter"],),
            )
        self.buffer.mark_failed(queue_ids["dead_letter"], "dead letter")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE offline_queue SET created_at = '2000-01-01T00:00:00+00:00'"
            )
            conn.execute(
                "UPDATE entity_baseline SET updated_at = '2000-01-01T00:00:00+00:00'"
            )

        dry_run = self.buffer.cleanup_retention(
            "2001-01-01T00:00:00+00:00",
            dry_run=True,
        )
        self.assertEqual(dry_run["synced_queue_records"], 1)
        self.assertEqual(dry_run["stale_baselines"], 1)
        self.assertEqual(dry_run["protected_unsynced_records"], 4)
        self.assertEqual(self.buffer.get_queue_stats()["SYNCED"], 1)

        executed = self.buffer.cleanup_retention(
            "2001-01-01T00:00:00+00:00",
            dry_run=False,
        )
        self.assertEqual(executed["synced_queue_records"], 1)
        self.assertEqual(executed["stale_baselines"], 1)
        stats = self.buffer.get_queue_stats()
        self.assertEqual(stats["SYNCED"], 0)
        self.assertEqual(stats["PENDING"], 1)
        self.assertEqual(stats["IN_FLIGHT"], 1)
        self.assertEqual(stats["FAILED"], 1)
        self.assertEqual(stats["DEAD_LETTER"], 1)
        self.assertIsNone(self.buffer.get_baseline("synced"))
        for status in ("pending", "in_flight", "failed", "dead_letter"):
            self.assertIsNotNone(self.buffer.get_baseline(status))

    def test_retention_rejects_timezone_free_cutoff(self):
        with self.assertRaisesRegex(ValueError, "timezone"):
            self.buffer.cleanup_retention("2020-01-01T00:00:00")

    def test_evicted_baseline_requires_refresh_before_edge_edits(self):
        device = EdgeDevice(node_id="retention-node", db_path=self.db_path)
        device.load_initial_baseline(
            "retained-entity",
            4,
            {"status": "STABLE"},
        )
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE entity_baseline
                SET updated_at = '2000-01-01T00:00:00+00:00'
                WHERE entity_id = 'retained-entity'
                """
            )
        device.buffer.cleanup_retention(
            "2001-01-01T00:00:00+00:00",
            dry_run=False,
        )

        with self.assertRaisesRegex(ValueError, "refresh it before editing"):
            device.apply_action(
                "retained-entity",
                lambda state: state.update(status="WARNING"),
            )

        device.load_initial_baseline(
            "retained-entity",
            5,
            {"status": "STABLE"},
        )
        delta = device.apply_action(
            "retained-entity",
            lambda state: state.update(status="WARNING"),
        )
        self.assertEqual(delta.baseline_version, 5)

    def test_failed_item_moves_to_dead_letter_after_retry_limit(self):
        delta = PatchDelta(
            entity_id="dead-letter",
            baseline_version=1,
            operations=[],
            origin_node_id="test_node",
        )
        queue_id = self.buffer.enqueue_delta(delta)

        for attempt in range(5):
            self.buffer.mark_failed(queue_id, f"timeout-{attempt}")

        stats = self.buffer.get_queue_stats()
        self.assertEqual(stats["DEAD_LETTER"], 1)
        self.assertEqual(len(self.buffer.get_pending_items()), 0)

    def test_signed_delta_survives_queue_storage_and_rebase(self):
        key = b"buffer-signing-key-with-at-least-32-bytes"
        signed_buffer = EdgeBuffer(
            db_path=self.db_path,
            signing_key=key,
            signature_key_id="key-1",
        )
        crdt_state = insert_replicated_list_element(
            ReplicatedListState(),
            CrdtDot(replica_id="node-a", counter=1),
            "entry",
        )
        delta = PatchDelta(
            delta_id="signed-delta",
            entity_id="signed-entity",
            baseline_version=1,
            state_snapshot={"status": "WARNING"},
            origin_node_id="node-a",
            crdt_updates={
                "logs": CrdtFieldUpdate(
                    policy_version=1,
                    kind="ordered_list",
                    state=crdt_state,
                )
            },
        )
        queue_id = signed_buffer.enqueue_delta(delta)

        stored = signed_buffer.get_pending_items()[0]["delta"]
        self.assertTrue(
            verify_delta_signature(stored, key, "node-a", "signed-delta")
        )

        rebased = signed_buffer.rebase_delta(
            queue_id=queue_id,
            baseline_version=2,
            operations=[PatchOperation(op="replace", path="status", value="CRITICAL")],
            state_snapshot={"status": "CRITICAL"},
        )
        self.assertTrue(
            verify_delta_signature(rebased, key, "node-a", "signed-delta")
        )
        self.assertEqual(
            rebased.crdt_updates["logs"].state,
            crdt_state,
        )


class SequentialTransport:
    def __init__(self):
        self.payloads = []

    def push_sync_payload(self, payload):
        self.payloads.append(payload)
        if len(self.payloads) == 1:
            state = {"inventory": {"bandage": 90}}
            return SyncResponse(
                status="COMMITTED_DIRECT",
                entity_id="incident",
                new_version=2,
                current_state=state,
            )
        state = DiffEngine.apply_patch(
            {"inventory": {"bandage": 90}},
            payload.delta.operations,
        )
        return SyncResponse(
            status="COMMITTED_DIRECT",
            entity_id="incident",
            new_version=3,
            current_state=state,
        )


class TestSequentialWorker(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_buffer.db")
        self.buffer = EdgeBuffer(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_worker_rebases_second_delta(self):
        first = PatchDelta(
            delta_id="first",
            entity_id="incident",
            baseline_version=1,
            operations=[PatchOperation(op="increment", path="inventory.bandage", value=-10)],
            state_snapshot={"inventory": {"bandage": 90}},
            origin_node_id="node",
        )
        second = PatchDelta(
            delta_id="second",
            entity_id="incident",
            baseline_version=1,
            operations=[PatchOperation(op="increment", path="inventory.bandage", value=-15)],
            state_snapshot={"inventory": {"bandage": 85}},
            origin_node_id="node",
        )
        self.buffer.enqueue_delta(first)
        self.buffer.enqueue_delta(second)

        transport = SequentialTransport()
        worker = SyncWorker(
            node_id="node",
            buffer=self.buffer,
            transport=transport,
        )
        synced = worker.sync_step()

        self.assertEqual(synced, 2)
        self.assertEqual(len(transport.payloads), 2)
        second_payload = transport.payloads[1]
        self.assertEqual(second_payload.baseline_version, 2)
        self.assertEqual(second_payload.delta.operations[0].value, -5)


class CrossEntityTransport:
    def push_sync_payload(self, payload):
        state = {"entity": payload.entity_id}
        return SyncResponse(
            status="COMMITTED_DIRECT",
            entity_id=payload.entity_id,
            new_version=2,
            current_state=state,
        )


class TestCrossEntityWorker(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_buffer.db")
        self.buffer = EdgeBuffer(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_cross_entity_deltas_are_not_rebased_together(self):
        first = PatchDelta(
            delta_id="a",
            entity_id="entity-a",
            baseline_version=1,
            operations=[PatchOperation(op="replace", path="status", value="WARNING")],
            state_snapshot={"status": "WARNING"},
            origin_node_id="node",
        )
        second = PatchDelta(
            delta_id="b",
            entity_id="entity-b",
            baseline_version=1,
            operations=[PatchOperation(op="replace", path="status", value="CRITICAL")],
            state_snapshot={"status": "CRITICAL"},
            origin_node_id="node",
        )
        self.buffer.enqueue_delta(first)
        self.buffer.enqueue_delta(second)

        transport = CrossEntityTransport()
        worker = SyncWorker(
            node_id="node",
            buffer=self.buffer,
            transport=transport,
        )
        synced = worker.sync_step()

        self.assertEqual(synced, 2)

    def test_worker_applies_context_policy_to_batch_size(self):
        for index in range(3):
            self.buffer.enqueue_delta(
                PatchDelta(
                    entity_id=f"entity-{index}",
                    baseline_version=1,
                    state_snapshot={"index": index},
                    origin_node_id="node",
                )
            )
        transport = CrossEntityTransport()
        worker = SyncWorker(
            node_id="node",
            buffer=self.buffer,
            transport=transport,
            context_provider=lambda: SyncContext(network_class="constrained"),
        )

        self.assertEqual(worker.sync_step(), 2)
        self.assertEqual(len(self.buffer.get_pending_items()), 1)

    def test_interrupted_inflight_delta_syncs_after_buffer_restart(self):
        delta = PatchDelta(
            delta_id="recovered",
            entity_id="recovered-entity",
            baseline_version=1,
            operations=[PatchOperation(op="replace", path="status", value="WARNING")],
            state_snapshot={"status": "WARNING"},
            origin_node_id="node",
        )
        queue_id = self.buffer.enqueue_delta(delta)
        self.buffer.mark_in_flight(queue_id)

        recovered_buffer = EdgeBuffer(db_path=self.db_path)
        worker = SyncWorker(
            node_id="node",
            buffer=recovered_buffer,
            transport=CrossEntityTransport(),
        )

        self.assertEqual(worker.sync_step(), 1)
        self.assertEqual(recovered_buffer.get_queue_stats()["SYNCED"], 1)
        self.assertEqual(recovered_buffer.get_pending_items(), [])


if __name__ == "__main__":
    unittest.main()
