import argparse
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import jwt

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from core.secrets import load_token_signing_keyring
from server.auth import TOKEN_AUDIENCE, TOKEN_ISSUER


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Issue an expiring service token for one device or service."
    )
    parser.add_argument("--subject", required=True, help="Unique node/service identity")
    parser.add_argument("--site", required=True, help="Site identifier")
    parser.add_argument(
        "--scope",
        action="append",
        required=True,
        help="Permission scope; repeat for multiple scopes",
    )
    parser.add_argument("--ttl-days", type=int, default=30)
    args = parser.parse_args()

    if not 1 <= args.ttl_days <= 120:
        parser.error("--ttl-days must be between 1 and 120")
    if len(set(args.scope)) != len(args.scope):
        parser.error("Scopes must not be repeated")

    try:
        active_kid, keys = load_token_signing_keyring()
    except ValueError as exc:
        parser.error(str(exc))
    if not keys:
        parser.error("SYNC_TOKEN_SIGNING_KEY or SYNC_TOKEN_SIGNING_KEYS must be configured")
    key = keys[active_kid]

    issued_at = datetime.now(timezone.utc)
    claims = {
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "sub": args.subject,
        "site": args.site,
        "scope": args.scope,
        "jti": str(uuid.uuid4()),
        "iat": issued_at,
        "exp": issued_at + timedelta(days=args.ttl_days),
    }
    print(jwt.encode(claims, key, algorithm="HS256", headers={"kid": active_kid}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
