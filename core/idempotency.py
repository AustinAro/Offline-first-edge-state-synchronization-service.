"""Canonical request fingerprints shared by hubs and site gateways."""

import hashlib
import json

from core.models import SyncPayload


def sync_payload_fingerprint(payload: SyncPayload) -> str:
    data = payload.model_dump(
        mode="json",
        exclude={
            "timestamp": True,
            "delta": {
                "delta_id": True,
                "created_at": True,
            },
        },
    )
    if payload.delta.crdt_updates is None:
        data["delta"].pop("crdt_updates", None)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
