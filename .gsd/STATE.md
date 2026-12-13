# STATE.md

## Current Position
- **Milestone**: Offline-first reliability and edge evolution
- **Phase**: 5 - Resilience Verification
- **Plan**: 5.1 - Deterministic Network Fault Simulation
- **Status**: In progress

## Verified Baseline
- Initial industry-readiness implementation is present.
- Current test baseline recorded in `.gsd/phases/1/VERIFICATION.md`: 31 tests passed.
- Edge queue priority ordering, exponential retry, dead-letter handling, and interrupted in-flight recovery already exist.
- Transport simulation already supports offline mode, latency, and packet-drop probability.
- Local tool check found no Zoocode or CodeRabbit CLI on `PATH`; CodeRabbit was previously noted as unauthenticated.

## Decisions
- Preserve current behavior by default; CRDT semantics will be explicitly opt-in.
- Use GSD phase plans for staged implementation and empirical verification.
- Do not add mobile-only, ML, raw-network-classification, or multi-hop features until a concrete deployment target is provided.
- Use a local review and test evidence if CodeRabbit cannot be authenticated.

## Next Steps
1. Execute Phase 5 plan 5.1: deterministic, repeatable network fault simulation and focused recovery tests.
2. Execute plan 5.2: multi-node fault/recovery integration coverage.
3. Continue through phases 6-9 as specified in `.gsd/ROADMAP.md`.
