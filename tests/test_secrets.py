import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core.secrets import get_secret, load_token_signing_keyring
from transport.client import TransportClient


class TestFileSecrets(unittest.TestCase):
    def test_transport_loads_bearer_token_from_secret_file(self):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as secret:
            secret.write("file-backed-token\n")
            secret_path = secret.name
        try:
            with patch.dict(
                os.environ,
                {"SYNC_API_TOKEN_FILE": secret_path},
                clear=False,
            ):
                os.environ.pop("SYNC_API_TOKEN", None)
                self.assertEqual(get_secret("SYNC_API_TOKEN"), "file-backed-token")
                client = TransportClient(base_url="https://sync.example")
                self.assertEqual(
                    client._auth_headers()["Authorization"],
                    "Bearer file-backed-token",
                )
        finally:
            os.remove(secret_path)

    def test_load_token_signing_keyring_supports_overlapping_keys(self):
        keyring = {
            "active": "key-2026-12",
            "keys": {
                "key-2026-11": "a" * 32,
                "key-2026-12": "b" * 32,
            },
        }
        with patch.dict(
            os.environ,
            {"SYNC_TOKEN_SIGNING_KEYS": json.dumps(keyring)},
            clear=False,
        ):
            active_kid, keys = load_token_signing_keyring()
            self.assertEqual(active_kid, "key-2026-12")
            self.assertEqual(set(keys.keys()), {"key-2026-11", "key-2026-12"})

    def test_load_token_signing_keyring_rejects_missing_active_or_short_key(self):
        with patch.dict(
            os.environ,
            {"SYNC_TOKEN_SIGNING_KEYS": json.dumps({"active": "missing", "keys": {"k1": "a" * 32}})},
            clear=False,
        ):
            with self.assertRaises(ValueError):
                load_token_signing_keyring()

        with patch.dict(
            os.environ,
            {"SYNC_TOKEN_SIGNING_KEYS": json.dumps({"active": "k1", "keys": {"k1": "short"}})},
            clear=False,
        ):
            with self.assertRaises(ValueError):
                load_token_signing_keyring()
