"""Regression test: inventory must stay exact when many actions are queued offline."""
import os
import tempfile
import unittest
from starlette.testclient import TestClient
from server.app import app, db
from edge.simulator import EdgeDevice
from core.models import SyncResponse


class TestQueueDepth(unittest.TestCase):
    def setUp(self):
        db.clear_all()
        self.client = TestClient(app)
        self.tmp = tempfile.mkdtemp()

    def _run(self, nodes, actions):
        entity = "queue_depth"
        state = {"status": "STABLE", "inventory": {"p": 5000}, "medical_logs": []}
        db.initialize_entity(entity, state, 1)
        devices = []
        for n in range(nodes):
            dev = EdgeDevice(f"n{n}", db_path=os.path.join(self.tmp, f"{nodes}_{actions}_{n}.db"))
            dev.buffer.clear_all()
            dev.load_initial_baseline(entity, 1, state)
            for a in range(actions):
                dev.log_medical_treatment(entity, f"P{n}-{a}", "p", 5, "STABLE", "medic")

            def push(payload, _c=self.client):
                r = _c.post("/api/sync", json=__import__("json").loads(payload.model_dump_json()))
                r.raise_for_status()
                return SyncResponse.model_validate(r.json())

            dev.transport.push_sync_payload = push
            devices.append(dev)
        for _ in range(100):
            for dev in devices:
                dev.trigger_sync()
            if all(sum(d.buffer.get_queue_stats()[k] for k in ("PENDING", "FAILED")) == 0 for d in devices):
                break
        final = db.get_entity(entity)["state"]
        return final["inventory"]["p"], len(final["medical_logs"])

    def test_more_than_one_batch_single_node(self):
        stock, logs = self._run(1, 12)
        self.assertEqual(stock, 5000 - 12 * 5)
        self.assertEqual(logs, 12)

    def test_multi_node_deep_queues(self):
        stock, logs = self._run(4, 25)
        self.assertEqual(stock, 5000 - 100 * 5)
        self.assertEqual(logs, 100)


if __name__ == "__main__":
    unittest.main()
