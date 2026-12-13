import unittest

from core.models import PatchDelta
from core.signatures import sign_delta, verify_delta_signature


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


if __name__ == "__main__":
    unittest.main()
