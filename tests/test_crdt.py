"""Convergence tests for opt-in replicated data types."""

import unittest

from core.crdt import (
    assign_register_value,
    canonical_crdt_json,
    delete_replicated_list_element,
    insert_replicated_list_element,
    merge_registers,
    merge_replicated_lists,
    replicated_list_values,
)
from core.models import (
    CrdtDot,
    MultiValueRegisterState,
    ReplicatedListState,
)


class TestReplicatedList(unittest.TestCase):
    def test_concurrent_insertions_converge_under_state_merge(self):
        empty = ReplicatedListState()
        root_dot = CrdtDot(replica_id="root", counter=1)
        base = insert_replicated_list_element(empty, root_dot, "root")
        left = insert_replicated_list_element(
            base,
            CrdtDot(replica_id="alpha", counter=1),
            "left",
            after=root_dot,
        )
        right = insert_replicated_list_element(
            base,
            CrdtDot(replica_id="beta", counter=1),
            "right",
            after=root_dot,
        )

        merged = merge_replicated_lists(left, right)
        self.assertEqual(merged, merge_replicated_lists(right, left))
        self.assertEqual(
            replicated_list_values(merged),
            ["root", "left", "right"],
        )
        self.assertEqual(
            merge_replicated_lists(merged, merged),
            merged,
        )

    def test_merge_is_associative_and_duplicate_delivery_is_idempotent(self):
        base = insert_replicated_list_element(
            ReplicatedListState(),
            CrdtDot(replica_id="root", counter=1),
            {"nested": [1]},
        )
        replicas = [
            insert_replicated_list_element(
                base,
                CrdtDot(replica_id=name, counter=1),
                name,
                after=CrdtDot(replica_id="root", counter=1),
            )
            for name in ("alpha", "beta", "gamma")
        ]
        left = merge_replicated_lists(
            merge_replicated_lists(replicas[0], replicas[1]),
            replicas[2],
        )
        right = merge_replicated_lists(
            replicas[0],
            merge_replicated_lists(replicas[1], replicas[2]),
        )

        self.assertEqual(left, right)
        self.assertEqual(merge_replicated_lists(left, replicas[0]), left)

    def test_delete_hides_only_the_deleted_element_not_concurrent_insertion(self):
        anchor = CrdtDot(replica_id="origin", counter=1)
        base = insert_replicated_list_element(
            ReplicatedListState(),
            anchor,
            "old",
        )
        deleted = delete_replicated_list_element(base, anchor)
        concurrent_insert = insert_replicated_list_element(
            base,
            CrdtDot(replica_id="editor", counter=1),
            "replacement",
            after=anchor,
        )

        merged = merge_replicated_lists(deleted, concurrent_insert)
        self.assertEqual(replicated_list_values(merged), ["replacement"])

    def test_insert_waits_for_unknown_anchor_and_attaches_when_it_arrives(self):
        missing_anchor = CrdtDot(replica_id="parent", counter=1)
        child = insert_replicated_list_element(
            ReplicatedListState(),
            CrdtDot(replica_id="child", counter=1),
            "child",
            after=missing_anchor,
        )
        self.assertEqual(replicated_list_values(child), ["child"])

        parent = insert_replicated_list_element(
            ReplicatedListState(),
            missing_anchor,
            "parent",
        )
        merged = merge_replicated_lists(child, parent)
        self.assertEqual(replicated_list_values(merged), ["parent", "child"])

    def test_reused_dot_with_different_element_is_rejected(self):
        dot = CrdtDot(replica_id="node", counter=1)
        first = insert_replicated_list_element(ReplicatedListState(), dot, "first")
        second = insert_replicated_list_element(ReplicatedListState(), dot, "second")

        with self.assertRaisesRegex(ValueError, "different elements"):
            merge_replicated_lists(first, second)

    def test_canonical_serialization_ignores_input_tuple_order(self):
        first = CrdtDot(replica_id="alpha", counter=1)
        second = CrdtDot(replica_id="beta", counter=1)
        state = ReplicatedListState(
            elements=(
                {"dot": second, "value": {"z": 1, "a": 2}},
                {"dot": first, "value": "first"},
            )
        )
        reversed_state = ReplicatedListState(elements=tuple(reversed(state.elements)))

        self.assertEqual(
            canonical_crdt_json(state),
            canonical_crdt_json(reversed_state),
        )


class TestMultiValueRegister(unittest.TestCase):
    def test_concurrent_values_are_preserved_and_later_assignment_supersedes(self):
        empty = MultiValueRegisterState()
        left = assign_register_value(
            empty,
            CrdtDot(replica_id="left", counter=1),
            "left value",
        )
        right = assign_register_value(
            empty,
            CrdtDot(replica_id="right", counter=1),
            "right value",
        )

        concurrent = merge_registers(left, right)
        self.assertEqual(
            [entry.value for entry in concurrent.values],
            ["left value", "right value"],
        )

        resolved = assign_register_value(
            concurrent,
            CrdtDot(replica_id="left", counter=2),
            "resolved value",
        )
        self.assertEqual(
            merge_registers(resolved, left),
            resolved,
        )
        self.assertEqual(
            merge_registers(resolved, right),
            resolved,
        )

    def test_register_merge_is_commutative_associative_and_idempotent(self):
        empty = MultiValueRegisterState()
        states = [
            assign_register_value(
                empty,
                CrdtDot(replica_id=replica, counter=1),
                replica,
            )
            for replica in ("alpha", "beta", "gamma")
        ]
        left = merge_registers(
            merge_registers(states[0], states[1]),
            states[2],
        )
        right = merge_registers(
            states[0],
            merge_registers(states[1], states[2]),
        )

        self.assertEqual(left, right)
        self.assertEqual(merge_registers(states[2], states[0]), merge_registers(states[0], states[2]))
        self.assertEqual(merge_registers(left, left), left)

    def test_register_rejects_reused_counter_and_non_json_values(self):
        state = assign_register_value(
            MultiValueRegisterState(),
            CrdtDot(replica_id="node", counter=2),
            "current",
        )
        with self.assertRaisesRegex(ValueError, "must advance"):
            assign_register_value(
                state,
                CrdtDot(replica_id="node", counter=2),
                "reused",
            )
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            assign_register_value(
                MultiValueRegisterState(),
                CrdtDot(replica_id="other", counter=1),
                object(),
            )

    def test_register_canonical_serialization_sorts_values_and_context(self):
        first = assign_register_value(
            MultiValueRegisterState(),
            CrdtDot(replica_id="alpha", counter=1),
            {"z": 1, "a": 2},
        )
        second = assign_register_value(
            MultiValueRegisterState(),
            CrdtDot(replica_id="beta", counter=1),
            "second",
        )
        merged = merge_registers(first, second)
        reversed_state = MultiValueRegisterState(
            context=tuple(reversed(merged.context)),
            values=tuple(reversed(merged.values)),
        )

        self.assertEqual(
            canonical_crdt_json(merged),
            canonical_crdt_json(reversed_state),
        )


if __name__ == "__main__":
    unittest.main()
