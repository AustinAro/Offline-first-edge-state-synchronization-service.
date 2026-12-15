"""Canonical HMAC signatures for offline mutation deltas."""

import hashlib
import hmac
import json
import re
import base64
import binascii
from dataclasses import dataclass
from typing import Dict, Optional

from core.models import PatchDelta

SIGNATURE_VERSION = 1
MIN_SIGNING_KEY_BYTES = 32
_SIGNATURE_PATTERN = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class NodeSigningKeys:
    active_key_id: str
    keys: Dict[str, bytes]


def load_node_key_registry(raw: Optional[str] = None) -> Dict[str, NodeSigningKeys]:
    """Parse node signing keys from protected JSON environment configuration."""
    if raw is None:
        import os
        from core.secrets import get_secret
        raw = get_secret("SYNC_NODE_KEYS")
    if not raw.strip():
        return {}

    try:
        config = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("SYNC_NODE_KEYS must contain valid JSON") from exc
    if not isinstance(config, dict):
        raise ValueError("SYNC_NODE_KEYS must be a JSON object")

    registry = {}
    for node_id, entry in config.items():
        if not isinstance(node_id, str) or not node_id or not isinstance(entry, dict):
            raise ValueError("Each node key entry must be an object with a node ID")
        active_key_id = entry.get("active")
        encoded_keys = entry.get("keys")
        if not isinstance(active_key_id, str) or not active_key_id:
            raise ValueError(f"Node '{node_id}' must specify an active key ID")
        if not isinstance(encoded_keys, dict) or not encoded_keys:
            raise ValueError(f"Node '{node_id}' must specify a non-empty keys object")

        decoded_keys = {}
        for key_id, encoded_key in encoded_keys.items():
            if not isinstance(key_id, str) or not key_id:
                raise ValueError(f"Node '{node_id}' contains an invalid key ID")
            if not isinstance(encoded_key, str):
                raise ValueError(f"Node '{node_id}' key values must be base64 strings")
            try:
                key = base64.b64decode(encoded_key, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(
                    f"Node '{node_id}' key '{key_id}' is not valid base64"
                ) from exc
            _validate_key(key)
            decoded_keys[key_id] = key
        if active_key_id not in decoded_keys:
            raise ValueError(f"Node '{node_id}' active key ID is not configured")
        registry[node_id] = NodeSigningKeys(active_key_id, decoded_keys)
    return registry


def canonical_delta_bytes(
    delta: PatchDelta,
    key: bytes,
    node_id: str,
    key_id: str,
    sync_id: str,
) -> bytes:
    """Serialize all mutation content and its identity using stable JSON."""
    _validate_key(key)
    if not node_id or node_id != delta.origin_node_id:
        raise ValueError("Signing node ID must match delta origin_node_id")
    if not key_id:
        raise ValueError("Signing key ID must not be empty")
    if not sync_id or sync_id != delta.delta_id:
        raise ValueError("Signing sync ID must match delta_id")

    unsigned_delta = delta.model_dump(
        mode="json",
        exclude={"signature_version", "signature_key_id", "signature"},
    )
    if delta.crdt_updates is None:
        unsigned_delta.pop("crdt_updates", None)
    envelope = {
        "signature_version": SIGNATURE_VERSION,
        "node_id": node_id,
        "key_id": key_id,
        "sync_id": sync_id,
        "delta": unsigned_delta,
    }
    return json.dumps(
        envelope,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sign_delta(
    delta: PatchDelta,
    key: bytes,
    node_id: str,
    key_id: str,
) -> PatchDelta:
    """Return a copy of the delta with an HMAC-SHA-256 signature."""
    message = canonical_delta_bytes(
        delta,
        key=key,
        node_id=node_id,
        key_id=key_id,
        sync_id=delta.delta_id,
    )
    signature = hmac.new(key, message, hashlib.sha256).hexdigest()
    return delta.model_copy(
        update={
            "signature_version": SIGNATURE_VERSION,
            "signature_key_id": key_id,
            "signature": signature,
        }
    )


def verify_delta_signature(
    delta: PatchDelta,
    key: bytes,
    node_id: str,
    sync_id: str,
) -> bool:
    """Verify the signature and its bound sender/sync identities."""
    _validate_key(key)
    if (
        delta.signature_version != SIGNATURE_VERSION
        or not delta.signature_key_id
        or not isinstance(delta.signature, str)
        or not _SIGNATURE_PATTERN.fullmatch(delta.signature)
        or node_id != delta.origin_node_id
        or sync_id != delta.delta_id
    ):
        return False

    message = canonical_delta_bytes(
        delta,
        key=key,
        node_id=node_id,
        key_id=delta.signature_key_id,
        sync_id=sync_id,
    )
    expected = hmac.new(key, message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, delta.signature)


def _validate_key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) < MIN_SIGNING_KEY_BYTES:
        raise ValueError(
            f"Signing keys must contain at least {MIN_SIGNING_KEY_BYTES} bytes"
        )
