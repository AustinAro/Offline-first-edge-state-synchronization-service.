# Opt-In CRDT Design

## Scope and compatibility

The primitives are opt-in: existing JSON documents, patch generation, and server reconciliation do not gain CRDT semantics by default. Phase 7.2 stores per-entity policies and CRDT metadata in separate SQLite tables, exposes authenticated policy/metadata endpoints, and carries typed updates inside the signed delta. Existing databases gain empty tables and remain unchanged until an entity field is configured.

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

During sync, an MVR field materializes as its single JSON value when only one live value remains, or as an array when concurrent values remain. The field's policy identifies the array as a set of concurrent register values; applications must account for the configured field's shape.

## Sync integration

- Configure a field only after its entity exists. `PUT /api/crdt-policy/{entity_id}` is authenticated in production; `GET` returns the policy version and typed metadata needed by replicas.
- Policies are additive and immutable: existing field types cannot be removed or changed. A policy version changes when new fields are added, and replicas must reload before sending updates under the new version.
- A `PatchDelta` may carry `crdt_updates`, each binding the policy version, kind, and full state. The delta signature covers these updates. New dots in an update must belong to its sending node; the reserved `__server__` replica seeds existing entity values.
- The server checks that configured fields use their corresponding CRDT metadata, merges them after ordinary conflict reconciliation, and writes resulting metadata with the entity state and audit entry in one transaction. A normal patch touching a configured field without its CRDT update is rejected.
- Ordinary fields retain their existing merge behavior. Configured entities cannot be reset with the ordinary state initialization endpoint because that would invalidate their causal metadata.

## Convergence and metadata retention

Both merge operations are state-based joins and must be commutative, associative, and idempotent for valid states. Reordered and duplicated state delivery therefore converges to the same result.

Deleted list elements, version-vector history, and other causal metadata cannot be safely pruned based on elapsed time: a replica may be offline indefinitely. A future compaction protocol must prove causal stability, for example by tracking acknowledgements from every replica or by explicitly expiring and reinitializing replicas under an application-approved policy. Phase 7.1 does not prune metadata.

## Limitations

- Replica identity provisioning and persistence of local counters remain client responsibilities.
- The list is an insertion-order CRDT, not a general sequence editor; moves and concurrent edits to the same element require application-level treatment.
- Tombstones and register causal context grow until a safe stability/compaction protocol exists.
- CRDT convergence does not enforce domain invariants such as inventory limits or mutually exclusive workflow transitions.
