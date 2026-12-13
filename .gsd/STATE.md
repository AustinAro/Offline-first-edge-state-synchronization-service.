# STATE.md

## Current Position
- **Milestone**: Offline-first reliability and edge evolution
- **Phase**: 6 - Mutation Provenance and Audit Integrity
- **Plan**: 6.3 - Tamper-Evident Audit Chain
- **Status**: In progress

## Verified Baseline
- Initial industry-readiness implementation is present.
- Current test baseline recorded in `.gsd/phases/1/VERIFICATION.md`: 31 tests passed.
- Current test suite: 46 tests passed after signed mutation support.
- Edge queue priority ordering, exponential retry, dead-letter handling, and interrupted in-flight recovery already exist.
- Transport simulation already supports offline mode, latency, and packet-drop probability.
- Local tool check found no Zoocode or CodeRabbit CLI on `PATH`; CodeRabbit was previously noted as unauthenticated.

## Decisions
- Preserve current behavior by default; CRDT semantics will be explicitly opt-in.
- Use GSD phase plans for staged implementation and empirical verification.
- Do not add mobile-only, ML, raw-network-classification, or multi-hop features until a concrete deployment target is provided.
- Use a local review and test evidence if CodeRabbit cannot be authenticated.

## Next Steps
1. Execute Phase 6 plan 6.3: add tamper-evident audit verification.
2. Production signing requires per-node key provisioning through the secret store.
3. Continue through phases 7-9 as specified in `.gsd/ROADMAP.md`.
