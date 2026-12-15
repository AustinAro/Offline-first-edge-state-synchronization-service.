"""Pure merge operations for explicitly opted-in CRDT state."""

import json
from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple, Union

from core.models import (
    CrdtDot,
    MultiValueRegisterEntry,
    MultiValueRegisterState,
    ReplicatedListElement,
    ReplicatedListState,
)


DotKey = Tuple[str, int]


def _dot_key(dot: CrdtDot) -> DotKey:
    return dot.replica_id, dot.counter


def _validate_json_value(value: Any) -> Any:
    seen_containers = set()

    def validate_value(current):
        if current is None or isinstance(current, (str, bool, int, float)):
            return
        if isinstance(current, dict):
            container_id = id(current)
            if container_id in seen_containers:
                return
            seen_containers.add(container_id)
            if any(not isinstance(key, str) for key in current):
                raise ValueError("CRDT values must use string JSON object keys")
            for child in current.values():
                validate_value(child)
        elif isinstance(current, list):
            container_id = id(current)
            if container_id in seen_containers:
                return
            seen_containers.add(container_id)
            for child in current:
                validate_value(child)
        else:
            raise ValueError("CRDT values must be valid JSON values")

    validate_value(value)
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("CRDT values must be valid JSON values") from error
    return deepcopy(value)


def merge_replicated_lists(
    left: ReplicatedListState,
    right: ReplicatedListState,
) -> ReplicatedListState:
    """Join two RGA-style list states, rejecting reused dots with new content."""
    elements: Dict[DotKey, ReplicatedListElement] = {}
    for element in left.elements + right.elements:
        _validate_json_value(element.value)
        key = _dot_key(element.dot)
        existing = elements.get(key)
        if existing is not None:
            if (
                _dot_key(existing.after) if existing.after is not None else None
            ) != (
                _dot_key(element.after) if element.after is not None else None
            ) or existing.value != element.value:
                raise ValueError("A replicated-list dot cannot identify different elements")
        else:
            elements[key] = element

    deleted = {
        _dot_key(dot): dot
        for dot in left.deleted + right.deleted
    }
    return ReplicatedListState(
        elements=tuple(
            ReplicatedListElement(
                dot=element.dot,
                after=element.after,
                value=_validate_json_value(element.value),
            )
            for _, element in sorted(elements.items())
        ),
        deleted=tuple(deleted[key] for key in sorted(deleted)),
    )


def insert_replicated_list_element(
    state: ReplicatedListState,
    dot: CrdtDot,
    value: Any,
    after: Optional[CrdtDot] = None,
) -> ReplicatedListState:
    """Insert an immutable element; an unknown anchor may arrive later."""
    element = ReplicatedListElement(
        dot=dot,
        after=after,
        value=_validate_json_value(value),
    )
    return merge_replicated_lists(
        state,
        ReplicatedListState(elements=(element,)),
    )


def delete_replicated_list_element(
    state: ReplicatedListState,
    dot: CrdtDot,
) -> ReplicatedListState:
    """Add an idempotent tombstone, including when its insertion is delayed."""
    return merge_replicated_lists(
        state,
        ReplicatedListState(deleted=(dot,)),
    )


def replicated_list_values(state: ReplicatedListState) -> List[object]:
    """Render list values in deterministic depth-first RGA order."""
    by_key = {_dot_key(element.dot): element for element in state.elements}
    deleted = {_dot_key(dot) for dot in state.deleted}
    children: Dict[Optional[DotKey], List[ReplicatedListElement]] = {}

    for element in state.elements:
        anchor_key = _dot_key(element.after) if element.after is not None else None
        parent_key = anchor_key if anchor_key in by_key else None
        children.setdefault(parent_key, []).append(element)

    for siblings in children.values():
        siblings.sort(key=lambda element: _dot_key(element.dot))

    rendered = []
    visited = set()

    def visit(element: ReplicatedListElement) -> None:
        key = _dot_key(element.dot)
        if key in visited:
            raise ValueError("Replicated list contains cyclic anchors")
        visited.add(key)
        if key not in deleted:
            rendered.append(_validate_json_value(element.value))
        for child in children.get(key, []):
            visit(child)

    for root in children.get(None, []):
        visit(root)

    if len(visited) != len(state.elements):
        raise ValueError("Replicated list contains cyclic or unreachable anchors")
    return rendered


def _context_dict(state: MultiValueRegisterState) -> Dict[str, int]:
    return dict(state.context)


def _observes(context: Dict[str, int], dot: CrdtDot) -> bool:
    return context.get(dot.replica_id, 0) >= dot.counter


def assign_register_value(
    state: MultiValueRegisterState,
    dot: CrdtDot,
    value: Any,
) -> MultiValueRegisterState:
    """Assign after observing the current state, superseding its live values."""
    context = _context_dict(state)
    if dot.counter <= context.get(dot.replica_id, 0):
        raise ValueError("Register assignment counter must advance its replica context")

    context[dot.replica_id] = dot.counter
    entry = MultiValueRegisterEntry(
        dot=dot,
        value=_validate_json_value(value),
    )
    return MultiValueRegisterState(
        context=tuple(sorted(context.items())),
        values=(entry,),
    )


def merge_registers(
    left: MultiValueRegisterState,
    right: MultiValueRegisterState,
) -> MultiValueRegisterState:
    """Join register states, preserving values concurrent with the other side."""
    left_context = _context_dict(left)
    right_context = _context_dict(right)
    left_values = {_dot_key(entry.dot): entry for entry in left.values}
    right_values = {_dot_key(entry.dot): entry for entry in right.values}
    merged_values = []

    for key in sorted(set(left_values) | set(right_values)):
        left_entry = left_values.get(key)
        right_entry = right_values.get(key)
        if left_entry is not None and right_entry is not None:
            if left_entry.value != right_entry.value:
                raise ValueError("A register dot cannot identify different values")
            selected = left_entry
        elif left_entry is not None:
            if _observes(right_context, left_entry.dot):
                continue
            selected = left_entry
        elif right_entry is not None:
            if _observes(left_context, right_entry.dot):
                continue
            selected = right_entry
        else:
            continue

        merged_values.append(
            MultiValueRegisterEntry(
                dot=selected.dot,
                value=_validate_json_value(selected.value),
            )
        )

    joined_context = {
        replica_id: max(
            left_context.get(replica_id, 0),
            right_context.get(replica_id, 0),
        )
        for replica_id in set(left_context) | set(right_context)
    }
    return MultiValueRegisterState(
        context=tuple(sorted(joined_context.items())),
        values=tuple(merged_values),
    )


def canonical_crdt_json(
    state: Union[ReplicatedListState, MultiValueRegisterState],
) -> str:
    """Serialize a CRDT state deterministically for hashing or transport."""
    if isinstance(state, ReplicatedListState):
        for element in state.elements:
            _validate_json_value(element.value)
        normalized = ReplicatedListState(
            elements=tuple(sorted(state.elements, key=lambda item: _dot_key(item.dot))),
            deleted=tuple(sorted(state.deleted, key=_dot_key)),
        )
    elif isinstance(state, MultiValueRegisterState):
        for entry in state.values:
            _validate_json_value(entry.value)
        normalized = MultiValueRegisterState(
            context=tuple(sorted(state.context)),
            values=tuple(sorted(state.values, key=lambda item: _dot_key(item.dot))),
        )
    else:
        raise TypeError("Expected a replicated-list or multi-value register state")

    return json.dumps(
        normalized.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def compact_replicated_list(
    state: ReplicatedListState,
    stable_context: Dict[str, int],
) -> ReplicatedListState:
    """
    Prune causally stable leaf tombstones without changing rendered order.

    A deleted element is only removed once all active replicas have observed its
    dot (via stable_context) AND it has no remaining elements anchored after it,
    preserving RGA depth-first ordering.
    """
    deleted_keys = {_dot_key(dot) for dot in state.deleted}
    element_keys = {_dot_key(element.dot) for element in state.elements}

    def is_stable(key: DotKey) -> bool:
        replica_id, counter = key
        return stable_context.get(replica_id, 0) >= counter

    remaining_elements = list(state.elements)
    changed = True
    while changed:
        changed = False
        referenced_anchors = {
            _dot_key(element.after)
            for element in remaining_elements
            if element.after is not None
        }
        next_elements = []
        for element in remaining_elements:
            key = _dot_key(element.dot)
            if (
                key in deleted_keys
                and key not in referenced_anchors
                and is_stable(key)
            ):
                changed = True
                continue
            next_elements.append(element)
        remaining_elements = next_elements

    remaining_element_keys = {_dot_key(element.dot) for element in remaining_elements}
    remaining_deleted = [
        dot
        for dot in state.deleted
        if _dot_key(dot) in remaining_element_keys
        or (
            _dot_key(dot) in element_keys
            and _dot_key(dot) in remaining_element_keys
        )
        or not is_stable(_dot_key(dot))
    ]
    return ReplicatedListState(
        elements=tuple(sorted(remaining_elements, key=lambda item: _dot_key(item.dot))),
        deleted=tuple(sorted(remaining_deleted, key=_dot_key)),
    )


def compact_register(
    state: MultiValueRegisterState,
    retired_replicas: set[str],
) -> MultiValueRegisterState:
    """Drop causal context entries for retired replicas not referenced by live values."""
    live_replicas = {entry.dot.replica_id for entry in state.values}
    prunable = retired_replicas - live_replicas
    if not prunable:
        return state
    filtered_context = tuple(
        (replica_id, counter)
        for replica_id, counter in sorted(state.context)
        if replica_id not in prunable
    )
    return MultiValueRegisterState(
        context=filtered_context,
        values=state.values,
    )
