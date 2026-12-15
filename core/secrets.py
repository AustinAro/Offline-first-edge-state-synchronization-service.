"""Helpers for environment and file-mounted deployment secrets."""

import json
import os
from pathlib import Path
from typing import Dict, Tuple


def get_secret(name: str, default: str = "") -> str:
    """Load NAME_FILE when configured, otherwise use NAME from the environment."""
    file_path = os.environ.get(f"{name}_FILE", "").strip()
    if file_path:
        try:
            return Path(file_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"Unable to read configured secret file for {name}.") from exc
    return os.environ.get(name, default).strip()


def load_token_signing_keyring() -> Tuple[str, Dict[str, str]]:
    """
    Load active and retained HS256 JWT signing keys for overlapping key rotation.

    Supports SYNC_TOKEN_SIGNING_KEYS[_FILE] JSON:
      {"active": "<kid>", "keys": {"<kid>": "<secret>=32+bytes", ...}}
    Falls back to single-key SYNC_TOKEN_SIGNING_KEY[_FILE] as key ID "default".
    """
    raw_keyring = get_secret("SYNC_TOKEN_SIGNING_KEYS")
    if raw_keyring:
        try:
            parsed = json.loads(raw_keyring)
        except json.JSONDecodeError as exc:
            raise ValueError("SYNC_TOKEN_SIGNING_KEYS must be valid JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("SYNC_TOKEN_SIGNING_KEYS must be a JSON object.")
        active = parsed.get("active")
        keys = parsed.get("keys")
        if not isinstance(active, str) or not active:
            raise ValueError("SYNC_TOKEN_SIGNING_KEYS must define an active key ID.")
        if not isinstance(keys, dict) or active not in keys:
            raise ValueError("SYNC_TOKEN_SIGNING_KEYS active key must exist in keys.")
        validated: Dict[str, str] = {}
        for kid, secret in keys.items():
            if not isinstance(kid, str) or not kid or not isinstance(secret, str):
                raise ValueError("SYNC_TOKEN_SIGNING_KEYS entries must map string IDs to strings.")
            if len(secret.encode("utf-8")) < 32:
                raise ValueError(f"JWT signing key '{kid}' must be at least 32 bytes.")
            validated[kid] = secret
        return active, validated

    single_key = get_secret("SYNC_TOKEN_SIGNING_KEY")
    if not single_key:
        return "", {}
    if len(single_key.encode("utf-8")) < 32:
        raise ValueError("Service-token signing key must be at least 32 bytes.")
    return "default", {"default": single_key}
