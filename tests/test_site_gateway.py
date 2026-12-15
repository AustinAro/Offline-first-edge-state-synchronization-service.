import asyncio
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import jwt
from httpx import ASGITransport

from core.models import PatchDelta, PatchOperation, SyncPayload
from server.app import app as hub_app
from server.app import db
from server.agent_reconciler import Agent
from edge.simulator import EdgeDevice
from transport.client import NetworkDroppedException
from site_gateway.app import GatewayOutbox, create_app


class CountingAsyncClient:
    def __init__(self, client):
        self.client = client
        self.post_count = 0

    async def post(self, *args, **kwargs):
        self.post_count += 1
        return await self.client.post(*args, **kwargs)

    async def get(self, *args, **kwargs):
        return await self.client.get(*args, **kwargs)


class TestSiteGateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous_environment = os.environ.get("ENVIRONMENT")
        self.previous_api_token = os.environ.get("SYNC_API_TOKEN")
        self.previous_genai_key = os.environ.get("GEMINI_API_KEY")
        self.previous_deterministic = os.environ.get(
            "SYNC_DETERMINISTIC_RECONCILIATION"
        )
        os.environ["ENVIRONMENT"] = "development"
        os.environ["SYNC_API_TOKEN"] = ""
        os.environ["GEMINI_API_KEY"] = ""
        os.environ["SYNC_DETERMINISTIC_RECONCILIATION"] = "true"
        db.clear_all()
        self.temp_dir = tempfile.TemporaryDirectory()

        hub_client = httpx.AsyncClient(
            transport=ASGITransport(app=hub_app),
            base_url="http://hub",
        )
        self.upstream = CountingAsyncClient(hub_client)
        outbox_path = os.path.join(self.temp_dir.name, "gateway.db")
        self.gateway_app = create_app(
            outbox_path=outbox_path,
            central_url="http://hub",
            batch_size=10,
            max_wait_seconds=0.5,
            response_timeout=2.0,
            upstream_client=self.upstream,
        )
        self.gateway = self.gateway_app.state.gateway
        await self.gateway.start()
        self.device_client = httpx.AsyncClient(
            transport=ASGITransport(app=self.gateway_app),
            base_url="http://site-gateway",
        )
        self.outbox_path = outbox_path

    async def asyncTearDown(self):
        await self.device_client.aclose()
        await self.gateway.stop()
        await self.upstream.client.aclose()
        self.temp_dir.cleanup()
        for key, previous in (
            ("ENVIRONMENT", self.previous_environment),
            ("SYNC_API_TOKEN", self.previous_api_token),
            ("GEMINI_API_KEY", self.previous_genai_key),
            ("SYNC_DETERMINISTIC_RECONCILIATION", self.previous_deterministic),
        ):
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous

    @staticmethod
    def inventory_payload(node_number):
        sync_id = f"sale-{node_number}"
        delta = PatchDelta(
            delta_id=sync_id,
            entity_id="store-17-inventory",
            baseline_version=1,
            operations=[
                PatchOperation(
                    op="increment",
                    path="inventory.widget",
                    value=-1,
                    previous_value=100,
                )
            ],
            state_snapshot={"inventory": {"widget": 99}},
            origin_node_id=f"pos-{node_number}",
        )
        return SyncPayload(
            sync_id=sync_id,
            node_id=f"pos-{node_number}",
            entity_id=delta.entity_id,
            baseline_version=1,
            delta=delta,
        )

    async def test_twenty_device_reconnect_items_forward_in_two_wan_batches(self):
        db.initialize_entity(
            "store-17-inventory",
            {"inventory": {"widget": 100}},
            initial_version=1,
        )
        payloads = [self.inventory_payload(i) for i in range(20)]

        responses = await asyncio.gather(
            *(
                self.device_client.post(
                    "/api/sync",
                    json=payload.model_dump(mode="json"),
                )
                for payload in payloads
            )
        )

        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertEqual(self.upstream.post_count, 2)
        self.assertEqual(
            db.get_entity("store-17-inventory")["state"]["inventory"]["widget"],
            80,
        )
        self.assertEqual(len(db.list_audit_logs("store-17-inventory")), 20)
        self.assertTrue(db.verify_audit_chain("store-17-inventory")["valid"])

        replay_payload = payloads[0].model_copy(
            update={
                "timestamp": "2000-01-01T00:00:00+00:00",
                "delta": payloads[0].delta.model_copy(
                    update={"created_at": "2000-01-01T00:00:00+00:00"}
                ),
            }
        )
        replay = await self.device_client.post(
            "/api/sync",
            json=replay_payload.model_dump(mode="json"),
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(self.upstream.post_count, 2)
        self.assertEqual(db.get_entity("store-17-inventory")["version"], 21)

    async def test_stale_clock_and_status_downgrade_do_not_override_severity(self):
        db.initialize_entity(
            "store-17-status",
            {"status": "CRITICAL"},
            initial_version=2,
        )
        delta = PatchDelta(
            delta_id="stale-status-sale-terminal",
            entity_id="store-17-status",
            baseline_version=1,
            operations=[
                PatchOperation(
                    op="replace",
                    path="status",
                    value="STABLE",
                    previous_value="CRITICAL",
                )
            ],
            state_snapshot={"status": "STABLE"},
            origin_node_id="pos-stale-clock",
            created_at="2000-01-01T00:00:00+00:00",
        )
        payload = SyncPayload(
            sync_id=delta.delta_id,
            node_id="pos-stale-clock",
            entity_id=delta.entity_id,
            baseline_version=1,
            delta=delta,
            timestamp="2000-01-01T00:00:00+00:00",
        )
        response = await self.device_client.post(
            "/api/sync",
            json=payload.model_dump(mode="json"),
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(db.get_entity("store-17-status")["state"]["status"], "CRITICAL")

    async def test_deterministic_policy_disables_external_llm_even_with_key(self):
        with patch.dict(
            os.environ,
            {
                "SYNC_DETERMINISTIC_RECONCILIATION": "true",
                "GEMINI_API_KEY": "configured-but-disabled",
            },
        ):
            agent = Agent()
        self.assertIsNone(agent._gemini_client)

    async def test_gateway_outbox_survives_reopen_before_hub_commit(self):
        payload = self.inventory_payload(99)
        store = GatewayOutbox(self.outbox_path)
        store.enqueue(payload)

        reopened = GatewayOutbox(self.outbox_path)
        pending = reopened.pending(limit=10)

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["sync_id"], payload.sync_id)
        with self.assertRaises(ValueError):
            reopened.enqueue(
                payload.model_copy(
                    update={
                        "delta": payload.delta.model_copy(
                            update={"state_snapshot": {"inventory": {"widget": 1}}}
                        )
                    }
                )
            )

    async def test_replica_endpoint_durably_accepts_before_hub_commit(self):
        payload = self.inventory_payload(88)
        response = await self.device_client.post(
            "/api/replicate",
            json=payload.model_dump(mode="json"),
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["durable"])
        self.assertEqual(response.json()["sync_id"], payload.sync_id)
        self.assertIsNone(self.gateway.outbox.get_response(payload.sync_id))
        self.assertEqual(self.gateway.outbox.pending_count(), 1)

    async def test_gateway_proxies_authoritative_baseline_reads(self):
        db.initialize_entity(
            "store-read",
            {"inventory": {"widget": 7}},
            initial_version=3,
        )

        response = await self.device_client.get("/api/state/store-read")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 3)
        self.assertEqual(
            response.json()["state"]["inventory"]["widget"],
            7,
        )

    async def test_service_token_revocation_is_enforced_by_gateway(self):
        key = "test-service-token-signing-key-with-32-bytes-minimum"
        now = datetime.now(timezone.utc)

        def token(subject, scopes):
            return jwt.encode(
                {
                    "iss": "agentic-edge-state-sync",
                    "aud": "agentic-edge-state-sync-api",
                    "sub": subject,
                    "site": "site-a",
                    "scope": scopes,
                    "jti": str(uuid.uuid4()),
                    "iat": now,
                    "exp": now + timedelta(minutes=5),
                },
                key,
                algorithm="HS256",
            )

        device_token = token("pos-88", ["sync:replicate"])
        admin_token = token("site-a-admin", ["identity:manage"])
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "AUTH_MODE": "service-token",
                "SITE_ID": "site-a",
                "SYNC_TOKEN_SIGNING_KEY": key,
            },
        ):
            first = await self.device_client.post(
                "/api/replicate",
                json=self.inventory_payload(88).model_dump(mode="json"),
                headers={"Authorization": f"Bearer {device_token}"},
            )
            self.assertEqual(first.status_code, 200, first.text)

            revoked = await self.device_client.post(
                "/api/admin/service-tokens/revoke",
                json={"token": device_token},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            self.assertEqual(revoked.status_code, 200)

            subsequent = await self.device_client.post(
                "/api/replicate",
                json=self.inventory_payload(89).model_dump(mode="json"),
                headers={"Authorization": f"Bearer {device_token}"},
            )
            self.assertEqual(subsequent.status_code, 401)

    async def test_strict_edge_action_waits_for_gateway_receipt(self):
        db_path = os.path.join(self.temp_dir.name, "strict-edge.db")
        device = EdgeDevice(
            node_id="pos-strict",
            db_path=db_path,
            replicate_before_ack=True,
        )
        device.load_initial_baseline(
            "store-strict",
            1,
            {"inventory": {"widget": 10}},
        )
        with patch.object(device.transport, "replicate_to_gateway") as replicate:
            delta = device.apply_action(
                "store-strict",
                lambda state: state["inventory"].update(widget=9),
                intent_summary="POS sale",
            )

        replicate.assert_called_once()
        self.assertEqual(replicate.call_args.args[0].sync_id, delta.delta_id)
        self.assertEqual(device.buffer.get_queue_stats()["PENDING"], 1)

    async def test_failed_replica_reports_saved_local_action_without_replaying(self):
        device = EdgeDevice(
            node_id="pos-replica-outage",
            db_path=os.path.join(self.temp_dir.name, "replica-outage.db"),
            replicate_before_ack=True,
        )
        device.load_initial_baseline(
            "store-replica-outage",
            1,
            {"inventory": {"widget": 10}},
        )
        with patch.object(
            device.transport,
            "replicate_to_gateway",
            side_effect=NetworkDroppedException("gateway unavailable"),
        ):
            with self.assertRaisesRegex(RuntimeError, "do not repeat the business action"):
                device.apply_action(
                    "store-replica-outage",
                    lambda state: state["inventory"].update(widget=9),
                    intent_summary="POS sale",
                )

        self.assertEqual(device.get_current_working_state("store-replica-outage")["inventory"]["widget"], 9)
        self.assertEqual(device.buffer.get_queue_stats()["PENDING"], 1)


if __name__ == "__main__":
    unittest.main()
