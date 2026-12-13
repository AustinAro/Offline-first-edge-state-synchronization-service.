import os
import unittest
from starlette.testclient import TestClient
from server.app import app


class TestProductionAuth(unittest.TestCase):

    def setUp(self):
        self.previous_environment = os.environ.get("ENVIRONMENT")
        self.previous_token = os.environ.get("SYNC_API_TOKEN")
        os.environ["ENVIRONMENT"] = "production"
        os.environ["SYNC_API_TOKEN"] = "test-secret"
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


if __name__ == "__main__":
    unittest.main()
