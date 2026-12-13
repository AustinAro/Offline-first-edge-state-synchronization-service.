# STATE.md

## Current Position
- **Milestone**: Offline-first reliability and edge evolution
- **Phase**: 9 - Integrated Fault Verification
- **Plan**: 9.1 - Integrated Chaos and Network Emulation Tests
- **Status**: Complete

## Verified Baseline
- Initial industry-readiness implementation is present.
- Current test baseline recorded in `.gsd/phases/1/VERIFICATION.md`: 31 tests passed.
- Current test suite: 82 tests passed with `python -m unittest discover -s tests -v`.
- Phase 6 is complete: signed offline mutations and a tamper-evident audit chain are implemented and verified.
- Phase 7 is complete: opt-in ordered-list and multi-value register CRDTs are integrated into sync.
- Phase 8 is complete: injectable resource-aware dispatch and explicit, safe retention/SQLite compaction are implemented.
- Phase 9 is complete: deterministic single- and multi-node fault matrices pass repeatedly.
- Edge queue priority ordering, exponential retry, dead-letter handling, and interrupted in-flight recovery already exist.
- Transport simulation already supports offline mode, latency, and packet-drop probability.
- Local tool check found no Zoocode or CodeRabbit CLI on `PATH`; CodeRabbit was previously noted as unauthenticated.

## Decisions
- Preserve current behavior by default; CRDT semantics will be explicitly opt-in.
- Use GSD phase plans for staged implementation and empirical verification.
- Do not add mobile-only, ML, raw-network-classification, or multi-hop features until a concrete deployment target is provided.
- Use a local review and test evidence if CodeRabbit cannot be authenticated.
- Verify audit chains by following their previous-hash links; legacy history backfill uses timestamp and log ID ordering.
- Store CRDT policy and metadata separately from user JSON; manage policy through an authenticated API.
- CRDT field policies are additive and immutable; clients must retain stable replica identities and causal metadata.

## Next Steps
1. Provision production signing keys per node through the deployment secret store before enabling production traffic.
2. Select a concrete mobile/deployment use case before implementing the deferred platform-specific or research-backlog items.
