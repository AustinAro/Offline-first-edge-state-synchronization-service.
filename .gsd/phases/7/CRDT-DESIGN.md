# Opt-In CRDT Design

## Scope and compatibility

This phase adds pure state representations and merge operations only. Existing JSON documents, patch generation, and server reconciliation do not gain CRDT metadata or semantics. A later integration must explicitly configure each CRDT field and define how the tagged state is stored and exchanged.

CRDT values are JSON payloads wrapped in typed metadata. Replica IDs must be stable and unique within the replication group; counters must increase monotonically for each replica. Reusing an identifier for different content is invalid input.

## Ordered lists: RGA-style anchored elements

Use an RGA-style representation with immutable inserted elements:

- Each element has a unique dot `(replica_id, counter)`, an optional `after` dot, and a JSON value.
- Insertion after the same anchor is ordered by the element dot: replica ID first, then counter. Traversal is depth-first, so descendants remain adjacent to their anchor.
- Deletion adds the exact element dot to a tombstone set. Tombstones win for that element, but a concurrent insertion with a different dot remains visible. An update is represented as deleting the old element and inserting a new element.
- Duplicate delivery is idempotent. Two different element definitions with the same dot are rejected rather than resolved arbitrarily.
- If an anchor has not arrived yet, its child is rendered at the root in deterministic dot order; it attaches to the anchor when that element later arrives. Cyclic anchors are invalid.
- Serialization sorts elements and tombstones by dot and JSON object keys canonically. Ordinary JSON arrays remain ordinary arrays unless a future field policy opts in.

Example: replicas A and B both insert after `root`. Their elements have distinct dots, so both merge results order them identically by dot. If A concurrently tombstones an existing element while B inserts a new element after it, the old element is hidden and the new insertion remains.

This deliberately favors a small state-based implementation over WOOT's richer positional metadata. It does not preserve user intent such as simultaneous moves; a move is delete-plus-insert and may appear at a different deterministic position.

## Multi-value registers

A register state contains a version vector and zero or more live `(dot, value)` entries. Assigning a value creates a new dot and records the version vector observed by that assignment. Merge joins version vectors and retains an entry unless the other state has causally observed that dot and therefore may have superseded it.

- Concurrent assignments remain as multiple values; the primitive does not silently choose a winner.
- A later assignment made after observing all current values supersedes those values.
- Duplicate delivery is idempotent; conflicting values with the same dot are invalid.
- Values and entries serialize in deterministic dot order.

Applications must decide how to present or resolve multiple live values. This primitive does not impose last-write-wins or domain-specific conflict policy.

## Convergence and metadata retention

Both merge operations are state-based joins and must be commutative, associative, and idempotent for valid states. Reordered and duplicated state delivery therefore converges to the same result.

Deleted list elements, version-vector history, and other causal metadata cannot be safely pruned based on elapsed time: a replica may be offline indefinitely. A future compaction protocol must prove causal stability, for example by tracking acknowledgements from every replica or by explicitly expiring and reinitializing replicas under an application-approved policy. Phase 7.1 does not prune metadata.

## Limitations

- Replica identity provisioning, persistence of local counters, field policy, API/wire integration, and migration are outside this primitive-only phase.
- The list is an insertion-order CRDT, not a general sequence editor; moves and concurrent edits to the same element require application-level treatment.
- Tombstones and register causal context grow until a safe stability/compaction protocol exists.
- CRDT convergence does not enforce domain invariants such as inventory limits or mutually exclusive workflow transitions.
