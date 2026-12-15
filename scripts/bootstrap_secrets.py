"""Create non-committed Docker Compose secrets for a new pilot deployment."""

import base64
import json
import os
import secrets
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt

ROOT = Path(__file__).resolve().parents[1]
SECRETS_DIR = ROOT / "secrets"
ISSUER = "agentic-edge-state-sync"
AUDIENCE = "agentic-edge-state-sync-api"


def write_secret(name: str, value: str) -> None:
    path = SECRETS_DIR / name
    with path.open("x", encoding="utf-8", newline="\n") as secret_file:
        secret_file.write(value)
        secret_file.write("\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def issue_hub_token(key: str, site: str) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": f"gateway-{site}",
        "site": "central",
        "scope": ["sync:forward", "state:read"],
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(days=30),
    }
    return jwt.encode(claims, key, algorithm="HS256")


def issue_device_token(key: str, node_id: str, site: str) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": node_id,
        "site": site,
        "scope": ["state:read", "sync:write", "sync:replicate"],
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(days=30),
    }
    return jwt.encode(claims, key, algorithm="HS256")


def issue_metrics_token(key: str) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "prometheus-scraper",
        "site": "central",
        "scope": ["metrics:read"],
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(days=30),
    }
    return jwt.encode(claims, key, algorithm="HS256", headers={"kid": "initial"})


def main() -> int:
    if SECRETS_DIR.exists() and any(SECRETS_DIR.iterdir()):
        print(
            "Refusing to overwrite existing files in secrets/. "
            "Back them up and remove them manually before bootstrapping again.",
            file=sys.stderr,
        )
        return 2
    SECRETS_DIR.mkdir(exist_ok=True)
    signing_key = secrets.token_urlsafe(48)
    node_registry = {}
    device_secrets = []
    for site, site_label in (("site-a", "site_a"), ("site-b", "site_b")):
        node_id = f"{site}-device-01"
        key_id = "initial"
        node_entry = {
            "active": key_id,
            "keys": {
                key_id: base64.b64encode(secrets.token_bytes(32)).decode("ascii")
            },
        }
        node_registry[node_id] = node_entry
        device_secrets.append(
            (f"{site_label}_device_01_node_key.json", json.dumps({node_id: node_entry}, indent=2))
        )
        device_secrets.append(
            (
                f"{site_label}_device_01_service_token.txt",
                issue_device_token(signing_key, node_id, site),
            )
        )
    write_secret("postgres_password.txt", secrets.token_urlsafe(36))
    write_secret("service_token_signing_key.txt", signing_key)
    write_secret("node_signing_keys.json", json.dumps(node_registry, indent=2))
    write_secret("site_a_hub_token.txt", issue_hub_token(signing_key, "site-a"))
    write_secret("site_b_hub_token.txt", issue_hub_token(signing_key, "site-b"))
    write_secret("metrics_read_token.txt", issue_metrics_token(signing_key))
    for name, value in device_secrets:
        write_secret(name, value)
    print("Created Compose secrets in secrets/. They are excluded from Git.")
    print("Created initial site-a/site-b device credentials; protect and provision them securely.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
