# Architecture

## Overview

The application synchronizes edge-generated state changes to a central FastAPI service. Edge changes are represented as `PatchDelta` objects, persisted in a local SQLite queue, and sent through an HTTP transport client. The server applies deltas directly when their baseline is current or routes stale updates through deterministic conflict rules and optional Gemini-assisted reconciliation.

## Components

| Component | Location | Responsibility |
|---|---|---|
| Core models and diffing | `core/models.py`, `core/diff_engine.py` | Define payload schemas and compute/apply state deltas |
| Edge device simulator | `edge/simulator.py` | Apply local actions and create deltas |
| Edge buffer | `edge/buffer.py` | Persist baselines and queued deltas in SQLite; order by priority and retry eligible failures |
| Sync worker | `edge/worker.py` | Rebase sequential queued changes, submit them, and update local baselines |
| Transport client | `transport/client.py` | Send HTTP requests and simulate offline, latency, and packet-drop conditions |
| API server | `server/app.py`, `server/auth.py` | Authenticate requests, expose state/sync/health endpoints, and coordinate updates |
| Server persistence | `server/database.py` | Store entity state, audit history, sync results, and idempotency fingerprints in SQLite |
| Conflict handling | `server/conflict_detector.py`, `server/agent_reconciler.py` | Detect divergence and validate deterministic or LLM-assisted merge results |
| User interfaces | `cli_client/app.py`, `web_dashboard/dashboard.py` | Inspect and operate the edge client and synchronization state |

## Data Flow

1. An edge action updates the local working state and `DiffEngine` creates a delta against its cached baseline.
2. `EdgeBuffer` stores the delta durably in SQLite. Queue retrieval orders eligible records by descending priority and then insertion order.
3. `SyncWorker` submits deltas through `TransportClient`; sequential deltas for one entity are rebased onto the most recent response.
4. The API validates the request and its idempotency fingerprint, compares baseline and server versions, and commits or reconciles the change.
5. The edge worker records success or bounded retry/dead-letter status and refreshes the cached authoritative baseline.

## Persistence and Integrations

- Edge and server state use SQLite; server connections enable WAL and full synchronization.
- FastAPI serves the synchronization API; HTTPX is used by edge transport.
- Gemini is optional. Deterministic reconciliation remains available without an external model.
- Streamlit provides the dashboard; Rich provides the terminal UI.

## Existing Reliability Features

- Priority-aware edge queueing and bounded exponential retry with dead-letter status.
- Recovery of interrupted `IN_FLIGHT` records on buffer startup.
- Sync ID idempotency and payload fingerprint binding.
- Sequential rebase of queued deltas for the same entity.
- Schema/domain validation of reconciliation results and deterministic fallback.
- Health/readiness endpoints, container configuration, and CI tests.

## Planned Evolution

Future work is tracked in `.gsd/ROADMAP.md`. The immediate roadmap focuses on deterministic fault testing, signed offline mutations and tamper-evident audit records, explicitly opted-in CRDT semantics, resource-aware scheduling, and safe retention. Mobile-platform APIs, on-device ML, raw 5G traffic classification, and multi-hop/fog topologies remain research items until the project has a concrete deployment target.
