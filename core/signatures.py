"""Canonical HMAC signatures for offline mutation deltas."""

import hashlib
import hmac
import json
import re

from core.models import PatchDelta

SIGNATURE_VERSION = 1
MIN_SIGNING_KEY_BYTES = 32
_SIGNATURE_PATTERN = re.compile(r"^[0-9a-f]{64}$")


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
