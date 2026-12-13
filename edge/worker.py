"""
Edge Sync Worker Thread.
Continuously or periodically scans the local SQLite buffer for pending state deltas,
verifies transport availability, and synchronizes with the Central Server.
"""

import logging
import threading
import time
from dataclasses import dataclass
from copy import deepcopy
from typing import Callable, Dict, Literal, Optional, Protocol
from core.models import SyncPayload
from edge.buffer import EdgeBuffer
from transport.client import TransportClient, NetworkDroppedException
from core.diff_engine import DiffEngine

logger = logging.getLogger("EdgeSyncWorker")


@dataclass(frozen=True)
class SyncContext:
    """Optional device/network telemetry supplied by a platform adapter."""

    network_class: Literal[
        "unknown",
        "offline",
        "constrained",
        "metered",
        "unmetered",
    ] = "unknown"
    estimated_bandwidth_bps: Optional[int] = None
    battery_percentage: Optional[int] = None
    is_charging: Optional[bool] = None

    def __post_init__(self):
        if self.network_class not in {
            "unknown",
            "offline",
            "constrained",
            "metered",
            "unmetered",
        }:
            raise ValueError("Unsupported network_class")
        if (
            self.estimated_bandwidth_bps is not None
            and self.estimated_bandwidth_bps <= 0
        ):
            raise ValueError("estimated_bandwidth_bps must be positive")
        if self.battery_percentage is not None and not (
            0 <= self.battery_percentage <= 100
        ):
            raise ValueError("battery_percentage must be between 0 and 100")


@dataclass(frozen=True)
class DispatchBudget:
    """Maximum queued work selected for one worker iteration."""

    batch_size: int
    max_payload_bytes: Optional[int] = None

    def __post_init__(self):
        if self.batch_size < 0:
            raise ValueError("batch_size cannot be negative")
        if self.max_payload_bytes is not None and self.max_payload_bytes <= 0:
            raise ValueError("max_payload_bytes must be positive")


class SyncContextProvider(Protocol):
    def __call__(self) -> SyncContext:
        """Return the latest available platform telemetry."""


class SyncDispatchPolicy:
    """Deterministic bounded dispatch policy; no telemetry preserves legacy defaults."""

    def __init__(
        self,
        default_batch_size: int = 5,
        maximum_batch_size: int = 5,
        low_bandwidth_threshold_bps: int = 256_000,
        medium_bandwidth_threshold_bps: int = 2_000_000,
        low_battery_threshold: int = 20,
    ):
        if default_batch_size < 1:
            raise ValueError("default_batch_size must be positive")
        if maximum_batch_size < default_batch_size:
            raise ValueError("maximum_batch_size must cover the default batch")
        if (
            low_bandwidth_threshold_bps <= 0
            or medium_bandwidth_threshold_bps <= low_bandwidth_threshold_bps
        ):
            raise ValueError("Bandwidth thresholds must be positive and ordered")
        if not 0 <= low_battery_threshold <= 100:
            raise ValueError("low_battery_threshold must be between 0 and 100")
        self.default_batch_size = default_batch_size
        self.maximum_batch_size = maximum_batch_size
        self.low_bandwidth_threshold_bps = low_bandwidth_threshold_bps
        self.medium_bandwidth_threshold_bps = medium_bandwidth_threshold_bps
        self.low_battery_threshold = low_battery_threshold

    def decide(self, context: Optional[SyncContext]) -> DispatchBudget:
        if context is None:
            return DispatchBudget(self.default_batch_size)
        if context.network_class == "offline":
            return DispatchBudget(batch_size=0)

        batch_size = self.default_batch_size
        payload_budget = None
        bandwidth = context.estimated_bandwidth_bps

        if bandwidth is not None:
            if bandwidth < self.low_bandwidth_threshold_bps:
                batch_size = 1
                payload_budget = 64 * 1024
            elif bandwidth < self.medium_bandwidth_threshold_bps:
                batch_size = min(batch_size, 2)
                payload_budget = 256 * 1024

        if context.network_class in {"constrained", "metered"}:
            batch_size = min(batch_size, 2)
            payload_budget = min(payload_budget or 256 * 1024, 256 * 1024)

        if (
            context.battery_percentage is not None
            and context.battery_percentage < self.low_battery_threshold
            and context.is_charging is not True
        ):
            batch_size = min(batch_size, 1)
            payload_budget = min(payload_budget or 128 * 1024, 128 * 1024)

        return DispatchBudget(
            batch_size=min(batch_size, self.maximum_batch_size),
            max_payload_bytes=payload_budget,
        )


class SyncWorker:
    """
    Background worker managing synchronization between local edge buffer
    and the central backend.
    """

    def __init__(
        self,
        node_id: str,
        buffer: EdgeBuffer,
        transport: TransportClient,
        poll_interval: float = 1.0,
        on_sync_event: Optional[Callable[[str, dict], None]] = None,
        context_provider: Optional[SyncContextProvider] = None,
        dispatch_policy: Optional[SyncDispatchPolicy] = None,
    ):
        self.node_id = node_id
        self.buffer = buffer
        self.transport = transport
        self.poll_interval = poll_interval
        self.on_sync_event = on_sync_event
        self.context_provider = context_provider
        self.dispatch_policy = dispatch_policy or SyncDispatchPolicy()
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start the background synchronization thread."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name=f"SyncWorker-{self.node_id}")
        self._thread.start()
        logger.info("Sync worker started for node %s", self.node_id)

    def stop(self) -> None:
        """Stop background worker gracefully."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        logger.info("Sync worker stopped for node %s", self.node_id)

    def _run_loop(self) -> None:
        while self._running:
            try:
                self.sync_step()
            except Exception as exc:
                logger.error("Unexpected error in sync worker loop: %s", exc)
            time.sleep(self.poll_interval)

    def sync_step(self) -> int:
        """
        Execute a single sync iteration.
        Returns the number of successfully synced queue items.
        """
        context = self.context_provider() if self.context_provider else None
        budget = self.dispatch_policy.decide(context)
        if budget.batch_size == 0:
            return 0

        pending_items = self.buffer.get_pending_items(
            limit=budget.batch_size,
            max_payload_bytes=budget.max_payload_bytes,
        )
        if not pending_items:
            return 0

        synced_count = 0
        previous_edge_snapshot_by_entity: Dict[str, dict] = {}
        server_state_by_entity: Dict[str, dict] = {}
        processed_entities = set()

        for item_index, item in enumerate(pending_items):
            if item.get("exceeds_payload_budget"):
                logger.warning(
                    "Dispatching oversized high-priority queue item queue_id=%s "
                    "payload_bytes=%s budget_bytes=%s as a single-item batch",
                    item["queue_id"],
                    item["payload_bytes"],
                    budget.max_payload_bytes,
                )
            queue_id = item["queue_id"]
            delta = item["delta"]
            entity_id = item["entity_id"]
            baseline_version = item["baseline_version"]

            if entity_id in processed_entities:
                # Sequential queued actions are rebased onto the latest server state.
                previous_edge_snapshot = previous_edge_snapshot_by_entity.get(entity_id)
                current_server_state = server_state_by_entity.get(entity_id)
                if previous_edge_snapshot is not None and current_server_state is not None:
                    original_edge_snapshot = deepcopy(delta.state_snapshot)
                    rebase_delta = DiffEngine.compute_delta(
                        entity_id=entity_id,
                        baseline_version=response.new_version,
                        baseline_state=previous_edge_snapshot,
                        current_state=original_edge_snapshot,
                        origin_node_id=self.node_id,
                        intent_summary=delta.intent_summary or "",
                        priority=delta.priority,
                    )
                    rebased_snapshot = DiffEngine.apply_patch(
                        target_state=current_server_state,
                        operations=rebase_delta.operations,
                    )
                    rebased = self.buffer.rebase_delta(
                        queue_id=queue_id,
                        baseline_version=response.new_version,
                        operations=rebase_delta.operations,
                        state_snapshot=rebased_snapshot,
                    )
                    delta = rebased
                    baseline_version = rebased.baseline_version
                    previous_edge_snapshot_by_entity[entity_id] = original_edge_snapshot
                    server_state_by_entity[entity_id] = deepcopy(rebased_snapshot)
            else:
                processed_entities.add(entity_id)
                previous_edge_snapshot_by_entity[entity_id] = deepcopy(delta.state_snapshot)
                cached = self.buffer.get_baseline(entity_id)
                if cached:
                    server_state_by_entity[entity_id] = deepcopy(cached["state"])

            payload = SyncPayload(
                sync_id=delta.delta_id,
                node_id=self.node_id,
                entity_id=entity_id,
                baseline_version=baseline_version,
                delta=delta
            )

            self.buffer.mark_in_flight(queue_id)

            try:
                # Transmit over transport layer
                response = self.transport.push_sync_payload(payload)

                # Server accepted & resolved the state
                self.buffer.mark_synced(queue_id)

                # Update local baseline cache with authoritative server state
                self.buffer.set_baseline(
                    entity_id=entity_id,
                    version=response.new_version,
                    state=response.current_state
                )
                server_state_by_entity[entity_id] = deepcopy(response.current_state)

                synced_count += 1

                if self.on_sync_event:
                    self.on_sync_event("SUCCESS", {
                        "queue_id": queue_id,
                        "entity_id": entity_id,
                        "new_version": response.new_version,
                        "status": response.status,
                        "conflict_detected": response.conflict_detected,
                        "reconciliation": response.reconciliation.model_dump() if response.reconciliation else None
                    })

            except NetworkDroppedException as net_err:
                self.buffer.mark_failed(queue_id, str(net_err))
                if self.on_sync_event:
                    self.on_sync_event("OFFLINE", {
                        "queue_id": queue_id,
                        "error": str(net_err)
                    })
                # If network is down, break loop for this cycle
                break
            except Exception as err:
                self.buffer.mark_failed(queue_id, str(err))
                if self.on_sync_event:
                    self.on_sync_event("ERROR", {
                        "queue_id": queue_id,
                        "error": str(err)
                    })

        return synced_count
