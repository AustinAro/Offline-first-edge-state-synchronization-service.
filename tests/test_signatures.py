import base64
import json
import unittest

from core.crdt import insert_replicated_list_element
from core.models import CrdtDot, CrdtFieldUpdate, PatchDelta, ReplicatedListState
from core.signatures import (
    load_node_key_registry,
    sign_delta,
    verify_delta_signature,
)


class TestDeltaSignatures(unittest.TestCase):
    def setUp(self):
        self.key = b"test-signing-key-with-at-least-32-bytes"
        self.delta = PatchDelta(
            delta_id="delta-1",
            entity_id="incident-1",
            baseline_version=3,
            state_snapshot={"status": "WARNING", "inventory": {"bandage": 10}},
            origin_node_id="node-a",
        )

    def test_signature_is_stable_and_verifies(self):
        signed = sign_delta(self.delta, self.key, "node-a", "key-1")

        self.assertEqual(
            sign_delta(self.delta, self.key, "node-a", "key-1").signature,
            signed.signature,
        )
        self.assertTrue(
            verify_delta_signature(signed, self.key, "node-a", "delta-1")
        )

    def test_modified_delta_content_is_rejected(self):
        signed = sign_delta(self.delta, self.key, "node-a", "key-1")
        changed = signed.model_copy(
            update={"state_snapshot": {"status": "CRITICAL"}}
        )

        self.assertFalse(
            verify_delta_signature(changed, self.key, "node-a", "delta-1")
        )

    def test_crdt_updates_are_covered_by_delta_signature(self):
        state = insert_replicated_list_element(
            ReplicatedListState(),
            CrdtDot(replica_id="node-a", counter=1),
            "entry",
        )
        delta = self.delta.model_copy(
            update={
                "crdt_updates": {
                    "logs": CrdtFieldUpdate(
                        policy_version=1,
                        kind="ordered_list",
                        state=state,
                    )
                }
            }
        )
        signed = sign_delta(delta, self.key, "node-a", "key-1")
        changed = signed.model_copy(
            update={
                "crdt_updates": {
                    "logs": CrdtFieldUpdate(
                        policy_version=1,
                        kind="ordered_list",
                        state=ReplicatedListState(),
                    )
                }
            }
        )

        self.assertFalse(
            verify_delta_signature(changed, self.key, "node-a", "delta-1")
        )

    def test_node_sync_key_and_malformed_signature_are_rejected(self):
        signed = sign_delta(self.delta, self.key, "node-a", "key-1")

        self.assertFalse(
            verify_delta_signature(signed, self.key, "node-b", "delta-1")
        )
        self.assertFalse(
            verify_delta_signature(signed, self.key, "node-a", "delta-2")
        )
        self.assertFalse(
            verify_delta_signature(signed, b"x" * 32, "node-a", "delta-1")
        )
        malformed = signed.model_copy(update={"signature": "not-hex"})
        self.assertFalse(
            verify_delta_signature(malformed, self.key, "node-a", "delta-1")
        )

    def test_signing_requires_consistent_identity_and_strong_key(self):
        with self.assertRaises(ValueError):
            sign_delta(self.delta, b"short", "node-a", "key-1")
        with self.assertRaises(ValueError):
            sign_delta(self.delta, self.key, "node-b", "key-1")

    def test_node_key_registry_supports_active_and_retained_keys(self):
        old_key = base64.b64encode(b"o" * 32).decode("ascii")
        active_key = base64.b64encode(b"a" * 32).decode("ascii")
        registry = load_node_key_registry(json.dumps({
            "node-a": {
                "active": "key-2",
                "keys": {"key-1": old_key, "key-2": active_key},
            }
        }))

        self.assertEqual(registry["node-a"].active_key_id, "key-2")
        self.assertEqual(registry["node-a"].keys["key-1"], b"o" * 32)
        self.assertEqual(registry["node-a"].keys["key-2"], b"a" * 32)

    def test_invalid_node_key_registry_is_rejected(self):
        with self.assertRaises(ValueError):
            load_node_key_registry("{")
        with self.assertRaises(ValueError):
            load_node_key_registry(json.dumps({
                "node-a": {"active": "missing", "keys": {}}
            }))
        with self.assertRaises(ValueError):
            load_node_key_registry(json.dumps({
                "node-a": {"active": "key-1", "keys": {"key-1": "short"}}
            }))


if __name__ == "__main__":
    unittest.main()
