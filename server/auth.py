import hmac
import os
from fastapi import Header, HTTPException
from core.models import SyncPayload
from core.signatures import load_node_key_registry, verify_delta_signature


def is_production() -> bool:
    return os.environ.get("ENVIRONMENT", "development").strip().lower() == "production"


def require_mutation_auth(
    authorization: str | None = Header(default=None),
) -> None:
    if not is_production():
        return

    token = os.environ.get("SYNC_API_TOKEN", "").strip()
    if not token:
        raise HTTPException(
            status_code=503,
            detail="Server authentication is not configured.",
        )

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer authentication required.")

    supplied = authorization.split(" ", 1)[1].strip()
    if not hmac.compare_digest(supplied, token):
        raise HTTPException(status_code=403, detail="Invalid API credentials.")


def verify_sync_payload_signature(payload: SyncPayload) -> None:
    """Enforce configured per-node signatures before sync state is touched."""
    required = is_production() or os.environ.get(
        "SYNC_REQUIRE_SIGNED_DELTAS", ""
    ).strip().lower() in {"1", "true", "yes"}
    delta = payload.delta
    has_signature = delta.signature is not None
    if not has_signature:
        if required:
            raise HTTPException(status_code=401, detail="A signed delta is required.")
        return

    try:
        registry = load_node_key_registry()
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Node signing configuration is invalid.",
        ) from exc

    node_keys = registry.get(payload.node_id)
    key_id = delta.signature_key_id
    if node_keys is None or key_id not in node_keys.keys:
        raise HTTPException(status_code=403, detail="Delta signature is not recognized.")

    if not verify_delta_signature(
        delta,
        node_keys.keys[key_id],
        node_id=payload.node_id,
        sync_id=payload.sync_id,
    ):
        raise HTTPException(status_code=403, detail="Delta signature is invalid.")
