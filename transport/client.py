"""
Transport Layer Client for Edge-to-Server Communication.
Provides HTTP communication with configurable network simulation
(offline toggling, latency, packet drop rate, and timeouts).
"""

import random
import time
import httpx
import os
from typing import Any, Dict, Optional
from core.models import SyncPayload, SyncResponse
from core.secrets import get_secret


class NetworkDroppedException(Exception):
    """Raised when transport simulation blocks network transmission."""
    pass


class TransportClient:
    """
    Simulates real-world cellular/satellite field connectivity with
    tunable offline toggles, artificial latency, and packet loss.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        timeout: float = 4.0,
        is_online: bool = True,
        simulated_latency_sec: float = 0.0,
        drop_probability: float = 0.0,
        api_token: Optional[str] = None,
        simulated_jitter_sec: float = 0.0,
        random_seed: Optional[int] = None,
    ):
        if simulated_latency_sec < 0:
            raise ValueError("simulated_latency_sec cannot be negative")
        if simulated_jitter_sec < 0:
            raise ValueError("simulated_jitter_sec cannot be negative")
        if not 0.0 <= drop_probability <= 1.0:
            raise ValueError("drop_probability must be between 0 and 1")

        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.is_online = is_online
        self.simulated_latency_sec = simulated_latency_sec
        self.simulated_jitter_sec = simulated_jitter_sec
        self.drop_probability = drop_probability
        self.api_token = (
            api_token
            if api_token is not None
            else get_secret("SYNC_API_TOKEN")
        )
        self._random = random.Random(random_seed)

    def set_online(self, online: bool) -> None:
        """Toggle edge connectivity status."""
        self.is_online = online

    def set_latency(self, seconds: float) -> None:
        """Set artificial transmission delay."""
        self.simulated_latency_sec = max(0.0, seconds)

    def _auth_headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _simulate_network_conditions(self) -> None:
        """Check if connection is alive or if simulated drop occurs."""
        if not self.is_online:
            raise NetworkDroppedException("Transport layer is in OFFLINE mode (Link Down).")

        if self._random.random() < self.drop_probability:
            raise NetworkDroppedException("Simulated packet drop / transmission timeout.")

        delay = self.simulated_latency_sec
        if self.simulated_jitter_sec:
            delay += self._random.uniform(
                -self.simulated_jitter_sec,
                self.simulated_jitter_sec,
            )
        if delay > 0:
            time.sleep(delay)

    def check_health(self) -> bool:
        """Probe if central server is reachable."""
        try:
            self._simulate_network_conditions()
            with httpx.Client(timeout=self.timeout) as client:
                res = client.get(
                    f"{self.base_url}/api/health",
                    headers=self._auth_headers(),
                )
                return res.status_code == 200
        except Exception:
            return False

    def push_sync_payload(self, payload: SyncPayload) -> SyncResponse:
        """Send SyncPayload to Central Server /api/sync endpoint."""
        self._simulate_network_conditions()

        try:
            with httpx.Client(timeout=self.timeout) as client:
                res = client.post(
                    f"{self.base_url}/api/sync",
                    json=payload.model_dump(),
                    headers=self._auth_headers()
                )
                res.raise_for_status()
                data = res.json()
                return SyncResponse.model_validate(data)
        except httpx.RequestError as exc:
            raise NetworkDroppedException(f"Network transport failure during sync: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"Server returned HTTP error {exc.response.status_code}: {exc.response.text}") from exc

    def replicate_to_gateway(self, payload: SyncPayload) -> None:
        """Require a durable site-gateway receipt before acknowledging a local action."""
        self._simulate_network_conditions()
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(
                    f"{self.base_url}/api/replicate",
                    json=payload.model_dump(mode="json"),
                    headers=self._auth_headers(),
                )
                response.raise_for_status()
                receipt = response.json()
                if receipt.get("sync_id") != payload.sync_id or receipt.get("durable") is not True:
                    raise ValueError("Site gateway returned an invalid durability receipt")
        except httpx.RequestError as exc:
            raise NetworkDroppedException(
                f"Site gateway replication failed: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Site gateway returned HTTP error {exc.response.status_code}: "
                f"{exc.response.text}"
            ) from exc

    def fetch_state(self, entity_id: str) -> Optional[Dict[str, Any]]:
        """Fetch authoritative state from server."""
        self._simulate_network_conditions()
        try:
            with httpx.Client(timeout=self.timeout) as client:
                res = client.get(
                    f"{self.base_url}/api/state/{entity_id}",
                    headers=self._auth_headers(),
                )
                if res.status_code == 404:
                    return None
                res.raise_for_status()
                return res.json()
        except Exception as exc:
            raise NetworkDroppedException(f"Failed to fetch state: {exc}") from exc
