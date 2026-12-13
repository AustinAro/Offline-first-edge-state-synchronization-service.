"""
Edge Application Simulator.
Simulates field actions on mobile tablets/devices (e.g., triage updates,
medication administration, inventory consumption) while seamlessly
handling offline buffering and differential diffing.
"""

from copy import deepcopy
from typing import Any, Callable, Dict, Optional
from core.diff_engine import DiffEngine
from core.models import PatchDelta, utc_now_iso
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
        api_token: Optional[str] = None
    ):
        self.node_id = node_id
        db_file = db_path or f"edge_buffer_{node_id}.db"
        self.buffer = EdgeBuffer(db_path=db_file)
        self.transport = TransportClient(base_url=server_url, api_token=api_token)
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
        priority: int = 0
    ) -> PatchDelta:
        """
        Executes a local action, computes differential delta against baseline,
        and safely buffers it into the SQLite queue.
        """
        cached = self.buffer.get_baseline(entity_id)
        baseline_version = cached["version"] if cached else 0
        baseline_state = cached["state"] if cached else {}

        # Working state before mutation
        working_state = self.get_current_working_state(entity_id)
        # Each queued delta describes only the change made by THIS action, i.e. it is
        # computed against the state just before the mutation (not against the cached
        # server baseline). Deltas computed against the baseline are cumulative, so
        # once an earlier queued item has been applied by the server the later ones
        # would re-apply the same changes (inventory over-deduction).
        pre_mutation_state = deepcopy(working_state)

        # Mutate
        mutator(working_state)
        self._local_uncommitted_state[entity_id] = deepcopy(working_state)

        # Compute incremental diff against the pre-mutation state; baseline_version
        # still records the server version this node last synchronized with.
        delta = DiffEngine.compute_delta(
            entity_id=entity_id,
            baseline_version=baseline_version,
            baseline_state=pre_mutation_state,
            current_state=working_state,
            origin_node_id=self.node_id,
            intent_summary=intent_summary,
            priority=priority
        )

        # Enqueue into local SQLite offline queue
        self.buffer.enqueue_delta(delta)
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
