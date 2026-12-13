import hmac
import os
from fastapi import Header, HTTPException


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
