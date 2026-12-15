import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
import jwt
from starlette.testclient import TestClient
from server.app import app


class TestProductionAuth(unittest.TestCase):

    def setUp(self):
        self.previous_environment = os.environ.get("ENVIRONMENT")
        self.previous_token = os.environ.get("SYNC_API_TOKEN")
        self.previous_auth_mode = os.environ.get("AUTH_MODE")
        self.previous_signing_key = os.environ.get("SYNC_TOKEN_SIGNING_KEY")
        self.previous_site_id = os.environ.get("SITE_ID")
        os.environ["ENVIRONMENT"] = "production"
        os.environ["SYNC_API_TOKEN"] = "test-secret"
        os.environ["AUTH_MODE"] = "legacy"
        self.client = TestClient(app)

    def tearDown(self):
        if self.previous_environment is None:
            os.environ.pop("ENVIRONMENT", None)
        else:
            os.environ["ENVIRONMENT"] = self.previous_environment

        if self.previous_token is None:
            os.environ.pop("SYNC_API_TOKEN", None)
        else:
            os.environ["SYNC_API_TOKEN"] = self.previous_token
        for key, previous in (
            ("AUTH_MODE", self.previous_auth_mode),
            ("SYNC_TOKEN_SIGNING_KEY", self.previous_signing_key),
            ("SITE_ID", self.previous_site_id),
        ):
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous

    def service_token(self, scopes, expires_at=None, site="central"):
        key = "test-service-token-signing-key-with-32-bytes-minimum"
        os.environ["AUTH_MODE"] = "service-token"
        os.environ["SYNC_TOKEN_SIGNING_KEY"] = key
        os.environ["SITE_ID"] = "central"
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {
                "iss": "agentic-edge-state-sync",
                "aud": "agentic-edge-state-sync-api",
                "sub": "test-device",
                "site": site,
                "scope": scopes,
                "jti": str(uuid.uuid4()),
                "iat": now,
                "exp": expires_at or now + timedelta(minutes=5),
            },
            key,
            algorithm="HS256",
        )

    def test_missing_bearer_token_is_rejected(self):
        response = self.client.post(
            "/api/state/auth_test",
            json={"state": {"status": "STABLE"}, "version": 1},
        )
        self.assertEqual(response.status_code, 401)

    def test_invalid_bearer_token_is_rejected(self):
        response = self.client.post(
            "/api/state/auth_test",
            json={"state": {"status": "STABLE"}, "version": 1},
            headers={"Authorization": "Bearer wrong"},
        )
        self.assertEqual(response.status_code, 403)

    def test_valid_bearer_token_is_accepted(self):
        response = self.client.post(
            "/api/state/auth_test",
            json={"state": {"status": "STABLE"}, "version": 1},
            headers={"Authorization": "Bearer test-secret"},
        )
        self.assertEqual(response.status_code, 200)

    def test_reset_is_disabled_in_production(self):
        response = self.client.post(
            "/api/reset",
            headers={"Authorization": "Bearer test-secret"},
        )
        self.assertEqual(response.status_code, 403)

    def test_state_and_audit_reads_require_auth_in_production(self):
        state_response = self.client.get("/api/state/auth_test")
        audit_response = self.client.get("/api/audit-logs")
        self.assertEqual(state_response.status_code, 401)
        self.assertEqual(audit_response.status_code, 401)

    def test_crdt_policy_management_requires_auth_in_production(self):
        get_response = self.client.get("/api/crdt-policy/auth_test")
        put_response = self.client.put(
            "/api/crdt-policy/auth_test",
            json={"fields": {"logs": "ordered_list"}},
        )

        self.assertEqual(get_response.status_code, 401)
        self.assertEqual(put_response.status_code, 401)

    def test_service_token_enforces_scope_and_expiration(self):
        limited_token = self.service_token(["state:write"])
        limited = self.client.get(
            "/api/state/missing",
            headers={"Authorization": f"Bearer {limited_token}"},
        )
        self.assertEqual(limited.status_code, 403)

        expired_token = self.service_token(
            ["state:read"],
            datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        expired = self.client.get(
            "/api/state/missing",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        self.assertEqual(expired.status_code, 401)

    def test_service_token_can_read_metrics_with_explicit_scope(self):
        token = self.service_token(["metrics:read"])
        response = self.client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("edge_sync_http_requests_total", response.text)

    def test_service_token_cannot_sync_for_another_node(self):
        token = self.service_token(["sync:write"])
        payload = {
            "sync_id": "sync-other-node",
            "node_id": "other-node",
            "entity_id": "entity",
            "baseline_version": 1,
            "delta": {
                "delta_id": "sync-other-node",
                "entity_id": "entity",
                "baseline_version": 1,
                "operations": [],
                "state_snapshot": {},
                "origin_node_id": "other-node",
            },
        }
        response = self.client.post(
            "/api/sync",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
