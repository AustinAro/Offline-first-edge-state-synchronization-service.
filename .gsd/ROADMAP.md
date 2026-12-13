---
milestone: Offline-first reliability and edge evolution
version: 2.0.0
updated: 2026-12-13
---

# Roadmap

> **Current phase:** 6 - Mutation provenance and audit integrity
> **Status:** planned

## Completed Baseline

The initial industry-readiness milestone is implemented and its test report records 31 passing tests. It includes API authentication, SQLite durability and idempotency, edge priority/retry/dead-letter queueing, safe reconciliation, Docker/CI, and operational documentation. Queue priority and bounded retry are existing features, not new roadmap work.

## Future Phases

### Phase 5: Resilience Verification
**Status:** complete
**Objective:** Make network fault scenarios reproducible and demonstrate eventual delivery without duplicate state changes.
**Plans:** `5.1-PLAN.md`, `5.2-PLAN.md`

### Phase 6: Mutation Provenance and Audit Integrity
**Status:** in progress
**Objective:** Authenticate queued offline mutations per node and detect tampering of committed audit history.
**Plans:** `6.1-PLAN.md`, `6.2-PLAN.md`, `6.3-PLAN.md`

### Phase 7: Explicit Conflict Data Types
**Status:** planned
**Objective:** Add opt-in ordered-list CRDT and multi-value register semantics without changing existing JSON merge behavior by default.
**Plans:** `7.1-PLAN.md`, `7.2-PLAN.md`

### Phase 8: Resource-Aware Sync and Lifecycle
**Status:** planned
**Objective:** Make sync policy responsive to available connectivity and add safe, configurable retention and compaction.
**Plans:** `8.1-PLAN.md`, `8.2-PLAN.md`

### Phase 9: Integrated Fault Verification
**Status:** planned
**Objective:** Exercise reconnect, duplicate delivery, network faults, and convergence across the completed synchronization features.
**Plans:** `9.1-PLAN.md`

## Research Backlog (Not Yet Approved for Implementation)

- On-device OCR, anomaly detection, or smart form validation need a specific product use case, target hardware, and model/runtime choice.
- Android WorkManager, iOS background scheduling, hardware-backed keys, and SQLCipher require a mobile deployment target; the current project is a Python simulator/service.
- Multi-hop cooperative scheduling, interest-filtered state, adaptive Merkle trees, hybrid operation/state synchronization, and multiple fog servers need a defined peer topology and protocol.
- Heterogeneous 5G protocol classification and task-offloading/service-caching research concern network traffic/fog infrastructure that this application does not currently ingest or operate.
- Semantic reconciliation for domain-specific contradictions remains application-specific; define the state schema and invariants before adding generic behavior.
- Hybrid Logical Clocks or server-authoritative timestamp checks are only needed if a future policy uses client timestamps for conflict winners; current conflict handling is version-based and semantic.

These are retained as research directions from `improvements.txt`, not promises that can be implemented safely without deployment requirements.

## Progress

| Phase | Status | Plans |
|---|---|---|
| 1-4 | complete | Initial industry-readiness milestone |
| 5 | complete | 2/2 |
| 6 | in progress | 2/3 |
| 7 | planned | 0/2 |
| 8 | planned | 0/2 |
| 9 | planned | 0/1 |
