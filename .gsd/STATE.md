# STATE.md

## Current Position
- **Milestone**: Offline-first reliability and edge evolution
- **Phase**: 7 - Explicit Conflict Data Types
- **Plan**: 7.2 - Integrate Opt-In CRDT Fields
- **Status**: Awaiting architectural decision

## Verified Baseline
- Initial industry-readiness implementation is present.
- Current test baseline recorded in `.gsd/phases/1/VERIFICATION.md`: 31 tests passed.
- Current test suite: 61 tests passed with `python -m unittest discover -s tests -v`.
- Phase 6 is complete: signed offline mutations and a tamper-evident audit chain are implemented and verified.
- Phase 7.1 is complete: opt-in RGA-style list and multi-value register primitives are implemented and tested, but not integrated into sync.
- Edge queue priority ordering, exponential retry, dead-letter handling, and interrupted in-flight recovery already exist.
- Transport simulation already supports offline mode, latency, and packet-drop probability.
- Local tool check found no Zoocode or CodeRabbit CLI on `PATH`; CodeRabbit was previously noted as unauthenticated.

## Decisions
- Preserve current behavior by default; CRDT semantics will be explicitly opt-in.
- Use GSD phase plans for staged implementation and empirical verification.
- Do not add mobile-only, ML, raw-network-classification, or multi-hop features until a concrete deployment target is provided.
- Use a local review and test evidence if CodeRabbit cannot be authenticated.
- Verify audit chains by following their previous-hash links; legacy history backfill uses timestamp and log ID ordering.

## Next Steps
1. Decide how CRDT field policies and metadata should be configured, persisted, and exposed before executing Phase 7 plan 7.2.
2. Continue through Phases 8-9 as specified in `.gsd/ROADMAP.md`.
3. Production signing requires per-node key provisioning through the secret store.
