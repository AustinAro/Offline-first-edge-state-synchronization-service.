import os
import inspect
from dataclasses import dataclass
from typing import FrozenSet, Optional

import jwt
from fastapi import Depends, Header, HTTPException, Request

from core.models import SyncPayload
from core.secrets import get_secret, load_token_signing_keyring
from core.signatures import load_node_key_registry, verify_delta_signature

TOKEN_ISSUER = "agentic-edge-state-sync"
TOKEN_AUDIENCE = "agentic-edge-state-sync-api"


@dataclass(frozen=True)
class ServicePrincipal:
    subject: str
    site_id: str
    scopes: FrozenSet[str]
    token_id: str
    expires_at: int


def is_production() -> bool:
    return os.environ.get("ENVIRONMENT", "development").strip().lower() == "production"


def _token_signing_keyring() -> tuple[str, dict[str, str]]:
    try:
        active_kid, keys = load_token_signing_keyring()
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Service-token signing key configuration is invalid.",
        ) from exc
    if not keys:
        raise HTTPException(
            status_code=503,
            detail="Service-token signing key is not configured or is too short.",
        )
    return active_kid, keys


def decode_service_token(token: str) -> ServicePrincipal:
    active_kid, keys = _token_signing_keyring()
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail="Service token is invalid.") from exc

    kid = header.get("kid")
    if kid is not None:
        if not isinstance(kid, str) or kid not in keys:
            raise HTTPException(status_code=401, detail="Service token key ID is not recognized.")
        candidate_keys = [keys[kid]]
    else:
        candidate_keys = [keys[active_kid]] + [
            secret for key_id, secret in keys.items() if key_id != active_kid
        ]

    claims = None
    last_error: Optional[Exception] = None
    for secret in candidate_keys:
        try:
            claims = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                issuer=TOKEN_ISSUER,
                audience=TOKEN_AUDIENCE,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "site", "scope", "jti"]},
            )
            break
        except jwt.ExpiredSignatureError as exc:
            raise HTTPException(status_code=401, detail="Service token has expired.") from exc
        except jwt.InvalidTokenError as exc:
            last_error = exc

    if claims is None:
        raise HTTPException(status_code=401, detail="Service token is invalid.") from last_error

    subject = claims.get("sub")
    site_id = claims.get("site")
    token_id = claims.get("jti")
    scopes = claims.get("scope")
    if (
        not isinstance(subject, str)
        or not subject
        or not isinstance(site_id, str)
        or not site_id
        or not isinstance(token_id, str)
        or not token_id
        or not isinstance(scopes, list)
        or any(not isinstance(scope, str) or not scope for scope in scopes)
    ):
        raise HTTPException(status_code=401, detail="Service-token claims are invalid.")
    return ServicePrincipal(
        subject,
        site_id,
        frozenset(scopes),
        token_id,
        int(claims["exp"]),
    )


async def require_mutation_auth(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Optional[ServicePrincipal]:
    if not is_production():
        return None

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer authentication required.")
    supplied = authorization.split(" ", 1)[1].strip()

    mode = os.environ.get("AUTH_MODE", "legacy").strip().lower()
    if mode == "service-token":
        principal = decode_service_token(supplied)
        database = request.app.state.db
        revoked = database.is_token_revoked(principal.token_id)
        if inspect.isawaitable(revoked):
            revoked = await revoked
        if revoked:
            raise HTTPException(status_code=401, detail="Service token has been revoked.")
        return principal

    legacy_token = get_secret("SYNC_API_TOKEN")
    if not legacy_token:
        raise HTTPException(
            status_code=503,
            detail="Server authentication is not configured.",
        )
    import hmac
    if not hmac.compare_digest(supplied, legacy_token):
        raise HTTPException(status_code=403, detail="Invalid API credentials.")
    return None


def require_scopes(*required_scopes: str):
    async def dependency(
        principal: Optional[ServicePrincipal] = Depends(require_mutation_auth),
    ) -> Optional[ServicePrincipal]:
        if principal is None:
            return None
        missing = set(required_scopes) - principal.scopes
        if missing:
            raise HTTPException(
                status_code=403,
                detail="Service token does not have the required permission.",
            )
        configured_site = os.environ.get("SITE_ID", "").strip()
        if configured_site and principal.site_id != configured_site:
            raise HTTPException(status_code=403, detail="Service token belongs to another site.")
        return principal
    return dependency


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
