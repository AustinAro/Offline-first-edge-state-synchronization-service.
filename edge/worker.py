"""
Edge Sync Worker Thread.
Continuously or periodically scans the local SQLite buffer for pending state deltas,
verifies transport availability, and synchronizes with the Central Server.
"""

import logging
import threading
import time
from copy import deepcopy
from typing import Callable, Dict, Optional
from core.models import SyncPayload
from edge.buffer import EdgeBuffer
from transport.client import TransportClient, NetworkDroppedException
from core.diff_engine import DiffEngine

logger = logging.getLogger("EdgeSyncWorker")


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
        on_sync_event: Optional[Callable[[str, dict], None]] = None
    ):
        self.node_id = node_id
        self.buffer = buffer
        self.transport = transport
        self.poll_interval = poll_interval
        self.on_sync_event = on_sync_event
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
        pending_items = self.buffer.get_pending_items(limit=5)
        if not pending_items:
            return 0

        synced_count = 0
        previous_edge_snapshot_by_entity: Dict[str, dict] = {}
        server_state_by_entity: Dict[str, dict] = {}
        processed_entities = set()

        for item_index, item in enumerate(pending_items):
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
