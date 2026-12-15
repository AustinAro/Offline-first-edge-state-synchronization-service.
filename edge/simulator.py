"""
Edge Application Simulator.
Simulates field actions on mobile tablets/devices (e.g., triage updates,
medication administration, inventory consumption) while seamlessly
handling offline buffering and differential diffing.
"""

from copy import deepcopy
import os
from typing import Any, Callable, Dict, Optional
from core.diff_engine import DiffEngine
from core.models import CrdtFieldUpdate, PatchDelta, SyncPayload, utc_now_iso
from core.signatures import load_node_key_registry
from edge.buffer import EdgeBuffer
from transport.client import TransportClient
from edge.worker import SyncWorker


class EdgeDevice:
    """
    Represents a field tablet or edge node running offline-first disaster response software.
    """

    def __init__(
        self,
        node_id: str,
        db_path: Optional[str] = None,
        server_url: str = "http://127.0.0.1:8000",
        api_token: Optional[str] = None,
        replicate_before_ack: Optional[bool] = None,
    ):
        self.node_id = node_id
        db_file = db_path or f"edge_buffer_{node_id}.db"
        node_keys = load_node_key_registry().get(node_id)
        self.buffer = EdgeBuffer(
            db_path=db_file,
            signing_key=node_keys.keys[node_keys.active_key_id] if node_keys else None,
            signature_key_id=node_keys.active_key_id if node_keys else None,
        )
        self.transport = TransportClient(base_url=server_url, api_token=api_token)
        self.replicate_before_ack = (
            os.environ.get("EDGE_REQUIRE_GATEWAY_REPLICA", "").strip().lower()
            in {"1", "true", "yes"}
            if replicate_before_ack is None
            else replicate_before_ack
        )
        self.worker = SyncWorker(
            node_id=self.node_id,
            buffer=self.buffer,
            transport=self.transport
        )
        self._local_uncommitted_state: Dict[str, Dict[str, Any]] = {}

    def set_online(self, is_online: bool) -> None:
        """Toggle device connectivity (online/offline)."""
        self.transport.set_online(is_online)

    def load_initial_baseline(self, entity_id: str, version: int, state: Dict[str, Any]) -> None:
        """Set baseline received from server or initial configuration."""
        self.buffer.set_baseline(entity_id, version, state)
        self._local_uncommitted_state[entity_id] = deepcopy(state)

    def get_current_working_state(self, entity_id: str) -> Dict[str, Any]:
        """Get the current working state on the device (including uncommitted local changes)."""
        if entity_id in self._local_uncommitted_state:
            return deepcopy(self._local_uncommitted_state[entity_id])

        cached = self.buffer.get_baseline(entity_id)
        if cached:
            self._local_uncommitted_state[entity_id] = deepcopy(cached["state"])
            return deepcopy(cached["state"])

        return {}

    def get_baseline_version(self, entity_id: str) -> int:
        """Get baseline version this node is currently branched from."""
        cached = self.buffer.get_baseline(entity_id)
        return cached["version"] if cached else 0

    def apply_action(
        self,
        entity_id: str,
        mutator: Callable[[Dict[str, Any]], None],
        intent_summary: str = "",
        priority: int = 0,
        crdt_updates: Optional[Dict[str, CrdtFieldUpdate]] = None,
    ) -> PatchDelta:
        """
        Executes a local action, computes differential delta against baseline,
        and safely buffers it into the SQLite queue.
        """
        cached = self.buffer.get_baseline(entity_id)
        if cached is None and self.buffer.was_baseline_evicted(entity_id):
            raise ValueError(
                f"Baseline for '{entity_id}' was evicted; refresh it before editing"
            )
        baseline_version = cached["version"] if cached else 0
        baseline_state = cached["state"] if cached else {}

        # Working state before mutation
        working_state = self.get_current_working_state(entity_id)

        # Mutate
        mutator(working_state)
        self._local_uncommitted_state[entity_id] = deepcopy(working_state)

        # Compute diff against authoritative baseline
        delta = DiffEngine.compute_delta(
            entity_id=entity_id,
            baseline_version=baseline_version,
            baseline_state=baseline_state,
            current_state=working_state,
            origin_node_id=self.node_id,
            intent_summary=intent_summary,
            priority=priority,
            crdt_updates=crdt_updates,
        )

        # Enqueue into local SQLite offline queue
        delta = self.buffer.prepare_delta(delta)
        self.buffer.enqueue_delta(delta)
        if self.replicate_before_ack:
            payload = SyncPayload(
                sync_id=delta.delta_id,
                node_id=self.node_id,
                entity_id=entity_id,
                baseline_version=baseline_version,
                delta=delta,
            )
            try:
                self.transport.replicate_to_gateway(payload)
            except Exception as exc:
                raise RuntimeError(
                    f"Delta '{delta.delta_id}' is saved locally but has no confirmed "
                    "site-gateway replica; do not repeat the business action."
                ) from exc
        return delta

    # --- Convenience Disaster Relief Actions ---

    def log_medical_treatment(
        self,
        entity_id: str,
        patient_id: str,
        medication: str,
        dosage_mg: int,
        triage_level: str,
        doctor_or_medic: str,
        notes: str = ""
    ) -> PatchDelta:
        """Simulate a medic logging an emergency treatment."""
        intent = f"{doctor_or_medic} administered {dosage_mg}mg {medication} to {patient_id} (Triage: {triage_level})"

        def mutate(state: Dict[str, Any]) -> None:
            # Update triage
            if "triage" not in state:
                state["triage"] = {}
            state["triage"]["patient_id"] = patient_id
            state["triage"]["urgency"] = triage_level
            state["triage"]["last_evaluated_by"] = doctor_or_medic
            state["triage"]["last_evaluated_at"] = utc_now_iso()

            # Decrement inventory
            if "inventory" not in state:
                state["inventory"] = {}
            current_inv = state["inventory"].get(medication, 0)
            state["inventory"][medication] = max(0, current_inv - dosage_mg)

            # Append medical log
            if "medical_logs" not in state:
                state["medical_logs"] = []
            state["medical_logs"].append({
                "patient_id": patient_id,
                "medication": medication,
                "dosage_mg": dosage_mg,
                "triage_level": triage_level,
                "provider": doctor_or_medic,
                "notes": notes,
                "timestamp": utc_now_iso()
            })

        priority = 90 if str(triage_level).upper() in {"CRITICAL", "EMERGENCY", "URGENT"} else 60
        return self.apply_action(
            entity_id,
            mutate,
            intent_summary=intent,
            priority=priority
        )

    def log_inventory_restock(
        self,
        entity_id: str,
        item_name: str,
        quantity: int,
        officer: str
    ) -> PatchDelta:
        """Simulate supply chain / logistics restock."""
        intent = f"{officer} restocked {quantity} units of {item_name}"

        def mutate(state: Dict[str, Any]) -> None:
            if "inventory" not in state:
                state["inventory"] = {}
            curr = state["inventory"].get(item_name, 0)
            state["inventory"][item_name] = curr + quantity

            if "supply_logs" not in state:
                state["supply_logs"] = []
            state["supply_logs"].append({
                "action": "RESTOCK",
                "item": item_name,
                "quantity": quantity,
                "officer": officer,
                "timestamp": utc_now_iso()
            })

        return self.apply_action(
            entity_id,
            mutate,
            intent_summary=intent,
            priority=40
        )

    def trigger_sync(self) -> int:
        """Manually trigger a sync iteration synchronously."""
        return self.worker.sync_step()
