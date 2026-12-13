# Retention and Compaction Safety

## Principles and defaults

- No cleanup runs at startup or on a timer. Operators call cleanup explicitly and review its dry-run report first.
- The default cutoff is none: no records are eligible until the caller supplies an ISO-8601 timestamp with a timezone.
- Queue and baseline cleanup runs transactionally. The same selection predicates are used for dry-run reporting and deletion.
- Audit, idempotency, and CRDT causal history are retained. The current protocol has no external audit checkpoint, idempotency expiry contract, or causal-stability acknowledgement from every replica.

## Edge queue retention

- Only `SYNCED` queue items with `created_at` older than the supplied cutoff are eligible for deletion.
- `PENDING`, `IN_FLIGHT`, `FAILED`, and `DEAD_LETTER` are always protected, regardless of age. Failed items still represent unaccepted work; dead-letter items require operator export/replay or an explicit disposition before any future deletion workflow.
- Dry-run reports eligible synced records and stale baseline candidates without modifying data. Execute mode deletes those same classes inside one SQLite write transaction.

## Cached baseline eviction

A baseline is eligible only when its `updated_at` is older than the cutoff and its entity has no queue item in `PENDING`, `IN_FLIGHT`, `FAILED`, or `DEAD_LETTER`. This avoids removing the base state needed to understand or rebase unsynchronized work. An eviction marker is persisted so an edge device rejects further local edits for that entity until an authoritative baseline is loaded again; a never-before-seen entity retains its existing initialization behavior.

## Server-side retention

- Audit logs are not pruned: deleting chain links would invalidate the current entity head and verification history. Safe pruning needs an externally anchored checkpoint protocol.
- `sync_results` and `sync_fingerprints` are not pruned: they jointly enforce idempotent retry behavior, and there is no negotiated maximum retry age for disconnected clients.
- CRDT elements, tombstones, register context, and policy are not pruned. Offline replicas may return arbitrarily late; Phase 7 defines causal acknowledgements/expiry as a prerequisite for garbage collection, and the current sync protocol does not provide them.
- SQLite file compaction (`VACUUM`) may reclaim free pages without deleting logical records. It is an explicit operator action with a dry-run report of file size and reclaimable pages; it is never run automatically.

## Recovery and operational contract

Export dead-letter payloads before manual archival or reset. Keep backups before retention or compaction and verify the backup before restore. Dry-run outputs are estimates at the time of the query; callers should rerun immediately before executing if concurrent writers are active. A cutoff must include a timezone and is normalized to UTC.
