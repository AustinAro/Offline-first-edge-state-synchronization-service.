"""Validation and materialization helpers for configured CRDT fields."""

from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from core.crdt import (
    assign_register_value,
    compact_register,
    compact_replicated_list,
    insert_replicated_list_element,
    merge_registers,
    merge_replicated_lists,
    replicated_list_values,
)
from core.retention import CRDT_REPLICA_RETENTION_DAYS, is_replica_expired
from core.models import (
    CrdtDot,
    CrdtFieldUpdate,
    MultiValueRegisterState,
    PatchOperation,
    ReplicatedListState,
)

SERVER_CRDT_REPLICA_ID = "__server__"


def _dot_key(dot: CrdtDot) -> Tuple[str, int]:
    return dot.replica_id, dot.counter


def get_json_path(state: Dict[str, Any], path: str) -> Any:
    value: Any = state
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            raise ValueError(f"Configured CRDT field '{path}' does not exist")
        value = value[part]
    return value


def set_json_path(state: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cursor: Any = state
    for part in parts[:-1]:
        if not isinstance(cursor, dict) or part not in cursor:
            raise ValueError(f"Configured CRDT field '{path}' does not exist")
        cursor = cursor[part]
    if not isinstance(cursor, dict) or parts[-1] not in cursor:
        raise ValueError(f"Configured CRDT field '{path}' does not exist")
    cursor[parts[-1]] = deepcopy(value)


def seed_crdt_field(
    kind: str,
    value: Any,
    policy_version: int,
) -> CrdtFieldUpdate:
    """Create stable server-owned metadata for an existing JSON field."""
    if kind == "ordered_list":
        if not isinstance(value, list):
            raise ValueError("ordered_list fields must contain a JSON array")
        state = ReplicatedListState()
        previous: Optional[CrdtDot] = None
        for counter, item in enumerate(value, start=1):
            dot = CrdtDot(replica_id=SERVER_CRDT_REPLICA_ID, counter=counter)
            state = insert_replicated_list_element(
                state,
                dot=dot,
                value=item,
                after=previous,
            )
            previous = dot
    elif kind == "multi_value_register":
        dot = CrdtDot(replica_id=SERVER_CRDT_REPLICA_ID, counter=1)
        state = assign_register_value(MultiValueRegisterState(), dot, value)
    else:
        raise ValueError(f"Unsupported CRDT field type '{kind}'")

    return CrdtFieldUpdate(
        policy_version=policy_version,
        kind=kind,
        state=state,
    )


def _path_overlaps(left: str, right: str) -> bool:
    return (
        left == right
        or left.startswith(right + ".")
        or right.startswith(left + ".")
    )


def _validate_update_origin(
    kind: str,
    stored: CrdtFieldUpdate,
    incoming: CrdtFieldUpdate,
    node_id: str,
) -> None:
    if node_id == SERVER_CRDT_REPLICA_ID:
        raise ValueError("The server CRDT replica ID is reserved")

    if kind == "ordered_list":
        stored_state = stored.state
        incoming_state = incoming.state
        if not isinstance(stored_state, ReplicatedListState) or not isinstance(
            incoming_state,
            ReplicatedListState,
        ):
            raise ValueError("CRDT list state does not match the configured type")

        stored_elements = {_dot_key(item.dot) for item in stored_state.elements}
        incoming_elements = {_dot_key(item.dot) for item in incoming_state.elements}
        stored_deleted = {_dot_key(dot) for dot in stored_state.deleted}
        stored_counters: Dict[str, int] = {}
        for item in stored_state.elements:
            stored_counters[item.dot.replica_id] = max(
                stored_counters.get(item.dot.replica_id, 0),
                item.dot.counter,
            )
        for element in incoming_state.elements:
            if _dot_key(element.dot) not in stored_elements:
                if element.dot.replica_id != node_id:
                    raise ValueError(
                        "New CRDT list elements must belong to the sending node"
                    )
                if element.dot.counter <= stored_counters.get(node_id, 0):
                    raise ValueError(
                        "New CRDT list element counters must advance the node sequence"
                    )
        for dot in incoming_state.deleted:
            if (
                _dot_key(dot) not in stored_deleted
                and _dot_key(dot) not in incoming_elements
                and _dot_key(dot) not in stored_elements
                and dot.replica_id != node_id
            ):
                raise ValueError("New CRDT tombstones must belong to the sending node")
        return

    stored_state = stored.state
    incoming_state = incoming.state
    if not isinstance(stored_state, MultiValueRegisterState) or not isinstance(
        incoming_state,
        MultiValueRegisterState,
    ):
        raise ValueError("CRDT register state does not match the configured type")

    stored_context = dict(stored_state.context)
    if not incoming_state.values:
        raise ValueError("Multi-value register updates must retain a live value")
    incoming_node_counter = dict(incoming_state.context).get(node_id, 0)
    if incoming_node_counter > stored_context.get(node_id, 0) and not any(
        entry.dot.replica_id == node_id
        and entry.dot.counter == incoming_node_counter
        for entry in incoming_state.values
    ):
        raise ValueError(
            "A new register context counter must identify a live node value"
        )
    for replica_id, counter in incoming_state.context:
        if counter > stored_context.get(replica_id, 0) and replica_id != node_id:
            raise ValueError("New CRDT register context must belong to the sending node")
    for entry in incoming_state.values:
        if (
            entry.dot.counter > stored_context.get(entry.dot.replica_id, 0)
            and entry.dot.replica_id != node_id
        ):
            raise ValueError("New CRDT register values must belong to the sending node")


def merge_configured_crdt_fields(
    state: Dict[str, Any],
    policy_fields: Dict[str, str],
    stored_states: Dict[str, CrdtFieldUpdate],
    incoming_updates: Optional[Dict[str, CrdtFieldUpdate]],
    operations: List[PatchOperation],
    node_id: str,
    policy_version: int,
) -> Tuple[Dict[str, Any], Dict[str, CrdtFieldUpdate]]:
    """Merge updates permitted by policy and materialize them over JSON state."""
    updates = incoming_updates or {}
    unknown_fields = set(updates) - set(policy_fields)
    if unknown_fields:
        raise ValueError(
            "CRDT updates include unconfigured fields: "
            + ", ".join(sorted(unknown_fields))
        )

    for operation in operations:
        for field_path in policy_fields:
            if _path_overlaps(operation.path, field_path) and field_path not in updates:
                raise ValueError(
                    f"CRDT update for configured field '{field_path}' is required"
                )

    merged_state = deepcopy(state)
    persisted_updates: Dict[str, CrdtFieldUpdate] = {}
    for field_path, kind in policy_fields.items():
        stored = stored_states.get(field_path)
        if stored is None:
            raise ValueError(f"CRDT state for configured field '{field_path}' is missing")
        if stored.kind != kind:
            raise ValueError(f"CRDT state for '{field_path}' does not match its policy")

        incoming = updates.get(field_path)
        current = stored
        if incoming is not None:
            if incoming.policy_version != policy_version:
                raise ValueError("CRDT policy changed; reload it and retry")
            if incoming.kind != kind:
                raise ValueError(
                    f"CRDT update for '{field_path}' does not match its policy"
                )
            _validate_update_origin(kind, stored, incoming, node_id)

            if kind == "ordered_list":
                if not isinstance(stored.state, ReplicatedListState) or not isinstance(
                    incoming.state,
                    ReplicatedListState,
                ):
                    raise ValueError("CRDT list state does not match its policy")
                merged_crdt_state = merge_replicated_lists(
                    stored.state,
                    incoming.state,
                )
                materialized = replicated_list_values(merged_crdt_state)
            else:
                if not isinstance(
                    stored.state,
                    MultiValueRegisterState,
                ) or not isinstance(incoming.state, MultiValueRegisterState):
                    raise ValueError("CRDT register state does not match its policy")
                merged_crdt_state = merge_registers(stored.state, incoming.state)
                values = [entry.value for entry in merged_crdt_state.values]
                materialized = values[0] if len(values) == 1 else values

            current = CrdtFieldUpdate(
                policy_version=policy_version,
                kind=kind,
                state=merged_crdt_state,
            )
            persisted_updates[field_path] = current
        else:
            if kind == "ordered_list":
                if not isinstance(current.state, ReplicatedListState):
                    raise ValueError("CRDT list state does not match its policy")
                materialized = replicated_list_values(current.state)
            else:
                if not isinstance(current.state, MultiValueRegisterState):
                    raise ValueError("CRDT register state does not match its policy")
                values = [entry.value for entry in current.state.values]
                materialized = values[0] if len(values) == 1 else values
            if get_json_path(merged_state, field_path) != materialized:
                raise ValueError(
                    f"CRDT update for configured field '{field_path}' is required"
                )

        set_json_path(merged_state, field_path, materialized)

    return merged_state, persisted_updates


def extract_observed_context(
    crdt_updates: Dict[str, CrdtFieldUpdate],
) -> Dict[str, int]:
    """Derive maximum observed per-replica counters from incoming CRDT updates."""
    observed: Dict[str, int] = {}
    for update in crdt_updates.values():
        if isinstance(update.state, ReplicatedListState):
            for element in update.state.elements:
                observed[element.dot.replica_id] = max(
                    observed.get(element.dot.replica_id, 0),
                    element.dot.counter,
                )
            for dot in update.state.deleted:
                observed[dot.replica_id] = max(
                    observed.get(dot.replica_id, 0),
                    dot.counter,
                )
        elif isinstance(update.state, MultiValueRegisterState):
            for replica_id, counter in update.state.context:
                observed[replica_id] = max(observed.get(replica_id, 0), counter)
    return observed


def compute_compaction_plan(
    states: Dict[str, CrdtFieldUpdate],
    replicas: List[Dict[str, Any]],
    retention_days: int = CRDT_REPLICA_RETENTION_DAYS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Compute 90-day replica retirements and safe CRDT state compaction."""
    retired_replicas: Set[str] = set()
    newly_retired: List[str] = []
    active_contexts: List[Dict[str, int]] = []

    for replica in replicas:
        replica_id = replica["replica_id"]
        if replica.get("retired_at"):
            retired_replicas.add(replica_id)
            continue
        if is_replica_expired(
            replica["last_seen_at"],
            retention_days=retention_days,
            now=now,
        ):
            retired_replicas.add(replica_id)
            newly_retired.append(replica_id)
        else:
            active_contexts.append(dict(replica.get("acked_context") or {}))

    if active_contexts:
        all_keys: Set[str] = set()
        for ctx in active_contexts:
            all_keys.update(ctx.keys())
        stable_context = {
            key: min(ctx.get(key, 0) for ctx in active_contexts)
            for key in all_keys
        }
    else:
        stable_context = extract_observed_context(states)

    compacted_states: Dict[str, CrdtFieldUpdate] = {}
    tombstones_removed = 0
    context_entries_removed = 0

    for field_path, update in states.items():
        if isinstance(update.state, ReplicatedListState):
            compacted_list = compact_replicated_list(update.state, stable_context)
            removed = len(update.state.deleted) - len(compacted_list.deleted)
            if compacted_list != update.state:
                compacted_states[field_path] = CrdtFieldUpdate(
                    policy_version=update.policy_version,
                    kind=update.kind,
                    state=compacted_list,
                )
                tombstones_removed += max(0, removed)
        elif isinstance(update.state, MultiValueRegisterState):
            compacted_reg = compact_register(update.state, retired_replicas)
            removed = len(update.state.context) - len(compacted_reg.context)
            if compacted_reg != update.state:
                compacted_states[field_path] = CrdtFieldUpdate(
                    policy_version=update.policy_version,
                    kind=update.kind,
                    state=compacted_reg,
                )
                context_entries_removed += max(0, removed)

    return {
        "newly_retired": sorted(newly_retired),
        "retired_replicas": sorted(retired_replicas),
        "compacted_states": compacted_states,
        "tombstones_removed": tombstones_removed,
        "context_entries_removed": context_entries_removed,
    }
