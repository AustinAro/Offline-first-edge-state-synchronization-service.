"""
Differential Diff Engine for Edge and Server state transitions.
Computes field-level granular deltas between a baseline state and a modified state,
and provides utilities to apply patches onto target states.
"""

from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple
from core.models import CrdtFieldUpdate, PatchDelta, PatchOperation, utc_now_iso


class DiffEngine:
    """
    Computes differences between two nested dictionary states and generates
    structured atomic patch operations.
    """

    @classmethod
    def compute_delta(
        cls,
        entity_id: str,
        baseline_version: int,
        baseline_state: Dict[str, Any],
        current_state: Dict[str, Any],
        origin_node_id: str,
        intent_summary: str = "",
        priority: int = 0,
        crdt_updates: Optional[Dict[str, CrdtFieldUpdate]] = None,
    ) -> PatchDelta:
        """
        Compare baseline_state and current_state and produce a PatchDelta.
        """
        operations = cls._diff_dict(baseline_state, current_state, prefix="")

        return PatchDelta(
            entity_id=entity_id,
            baseline_version=baseline_version,
            operations=operations,
            state_snapshot=deepcopy(current_state),
            created_at=utc_now_iso(),
            origin_node_id=origin_node_id,
            intent_summary=intent_summary,
            priority=priority,
            crdt_updates=crdt_updates,
        )

    @classmethod
    def _diff_dict(
        cls,
        base: Dict[str, Any],
        curr: Dict[str, Any],
        prefix: str = ""
    ) -> List[PatchOperation]:
        ops: List[PatchOperation] = []

        all_keys = set(base.keys()).union(curr.keys())
        for key in sorted(all_keys):
            path = f"{prefix}.{key}" if prefix else str(key)

            # Key added
            if key not in base:
                ops.append(
                    PatchOperation(
                        op="add",
                        path=path,
                        value=deepcopy(curr[key]),
                        previous_value=None
                    )
                )
            # Key removed
            elif key not in curr:
                ops.append(
                    PatchOperation(
                        op="remove",
                        path=path,
                        value=None,
                        previous_value=deepcopy(base[key])
                    )
                )
            else:
                base_val = base[key]
                curr_val = curr[key]

                if base_val == curr_val:
                    continue

                # Recursive diff for nested dictionaries
                if isinstance(base_val, dict) and isinstance(curr_val, dict):
                    ops.extend(cls._diff_dict(base_val, curr_val, prefix=path))
                # Numeric delta / increment detection
                elif isinstance(base_val, (int, float)) and isinstance(curr_val, (int, float)):
                    diff_amt = curr_val - base_val
                    ops.append(
                        PatchOperation(
                            op="increment",
                            path=path,
                            value=diff_amt,
                            previous_value=base_val
                        )
                    )
                # List modification
                elif isinstance(base_val, list) and isinstance(curr_val, list):
                    # Check if items were simply appended
                    if len(curr_val) > len(base_val) and curr_val[:len(base_val)] == base_val:
                        new_items = curr_val[len(base_val):]
                        for item in new_items:
                            ops.append(
                                PatchOperation(
                                    op="append",
                                    path=path,
                                    value=deepcopy(item),
                                    previous_value=None
                                )
                            )
                    else:
                        ops.append(
                            PatchOperation(
                                op="replace",
                                path=path,
                                value=deepcopy(curr_val),
                                previous_value=deepcopy(base_val)
                            )
                        )
                else:
                    ops.append(
                        PatchOperation(
                            op="replace",
                            path=path,
                            value=deepcopy(curr_val),
                            previous_value=deepcopy(base_val)
                        )
                    )

        return ops

    @classmethod
    def apply_patch(
        cls,
        target_state: Dict[str, Any],
        operations: List[PatchOperation]
    ) -> Dict[str, Any]:
        """
        Apply a list of patch operations directly onto a target dictionary.
        Returns a new mutated copy without modifying input.
        """
        state = deepcopy(target_state)

        for op in operations:
            parts = op.path.split(".")
            cursor = state

            for part in parts[:-1]:
                if part not in cursor or not isinstance(cursor[part], dict):
                    cursor[part] = {}
                cursor = cursor[part]

            final_key = parts[-1]

            if op.op in ("replace", "add"):
                cursor[final_key] = deepcopy(op.value)
            elif op.op == "remove":
                cursor.pop(final_key, None)
            elif op.op == "increment":
                current_num = cursor.get(final_key, 0)
                if isinstance(current_num, (int, float)) and isinstance(op.value, (int, float)):
                    cursor[final_key] = current_num + op.value
                else:
                    cursor[final_key] = op.value
            elif op.op == "append":
                if final_key not in cursor or not isinstance(cursor[final_key], list):
                    cursor[final_key] = []
                cursor[final_key].append(deepcopy(op.value))

        return state

    @classmethod
    def reconstruct_baseline(
        cls,
        edge_state: Dict[str, Any],
        operations: List[PatchOperation]
    ) -> Dict[str, Any]:
        """
        Reconstruct the original baseline state from an edge snapshot
        and its recorded patch operations.
        """
        baseline = deepcopy(edge_state)
        for op in operations:
            parts = op.path.split(".")
            cursor = baseline
            for part in parts[:-1]:
                if part not in cursor or not isinstance(cursor[part], dict):
                    cursor[part] = {}
                cursor = cursor[part]
            final_key = parts[-1]

            if op.previous_value is not None:
                cursor[final_key] = deepcopy(op.previous_value)
            elif op.op == "add":
                cursor.pop(final_key, None)
            elif op.op == "increment" and isinstance(op.value, (int, float)):
                curr_v = cursor.get(final_key, 0)
                cursor[final_key] = curr_v - op.value
            elif op.op == "append" and isinstance(cursor.get(final_key), list):
                if cursor[final_key] and cursor[final_key][-1] == op.value:
                    cursor[final_key].pop()

        return baseline

