# Agentic Edge State Synchronizer

Offline-first edge state synchronization with differential deltas, persistent buffering, conflict detection, and deterministic/LLM-assisted reconciliation.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

Run the Streamlit dashboard in a second terminal:

```powershell
streamlit run web_dashboard/dashboard.py
```

Run the edge terminal:

```powershell
python cli_client/app.py
```

## Configuration

Copy `.env.example` to `.env` and set values.

| Variable | Required in production | Purpose |
|---|---|---|
| `ENVIRONMENT` | Yes | Use `production` to enforce authentication |
| `AUTH_MODE` | Yes | `service-token` enables scoped, expiring JWT credentials |
| `SYNC_TOKEN_SIGNING_KEY_FILE` | With service tokens | File-mounted HS256 signing key (minimum 32 bytes) |
| `SYNC_ALLOWED_ORIGINS` | Recommended | Comma-separated dashboard origins |
| `SYNC_NODE_KEYS_FILE` | Yes | File-mounted per-node HMAC signing-key registry |
| `SYNC_RECONCILIATION_POLICY_FILE` | Yes | JSON policy for numeric, severity, and array merge paths |
| `SYNC_RECONCILIATION_MODE` | Recommended | `deterministic` or `agent`; deterministic is the Compose default |
| `SYNC_RATE_LIMIT_PER_MINUTE` | No | Per-node fixed-window sync request ceiling (default 120) |
| `PGHOST` / `PG_PASSWORD_FILE` | Compose | Select PostgreSQL instead of local SQLite |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | No | Enable OpenTelemetry OTLP trace export when configured |
| `SERVER_DB_PATH` | No | Server SQLite database path |
| `EDGE_DB_PATH` | No | Default edge SQLite database path |

Development mode intentionally allows local mutation for demos. The Compose deployment
uses per-service tokens and denies reset operations. The older shared bearer-token mode
remains available for compatibility, but is not recommended for new production deployments.

### Signed edge mutations

When signed deltas are enabled, each edge node signs its complete delta with HMAC-SHA-256 before storing it in the offline queue. The server verifies the signature before recording an idempotency fingerprint or changing state. Signatures detect queued-payload modification; they do not replace HTTPS, bearer authentication, or hardware-backed key storage.

Generate a distinct high-entropy key for each node (at least 32 random bytes), base64-encode it, and provide the active key ID plus retained keys through `SYNC_NODE_KEYS` (or `SYNC_NODE_KEYS_FILE`). The value is JSON in this shape:

```json
{
  "edge-node-01": {
    "active": "key-2026-01",
    "keys": {
      "key-2026-01": "<base64-encoded-32-byte-secret>"
    }
  }
}
```

Configure the server with the registry for all allowed nodes. Configure each edge with only its own node entry. Keep retired key IDs available on the server while offline queues signed with them may still reconnect; remove them only after those queues are drained or explicitly retired. Never commit actual keys.

`SYNC_REQUIRE_SIGNED_DELTAS=true` enforces signatures in development/test environments too. Production always requires signed deltas. Update and provision edge clients before switching a deployment to production.

Example request:

```powershell
curl.exe -H "Authorization: Bearer $env:SYNC_API_TOKEN" http://127.0.0.1:8000/api/ready
```

### Opt-in CRDT fields

CRDT handling is disabled by default. Initialize an entity first, then configure its fields through the authenticated policy API:

```powershell
curl.exe -X PUT http://127.0.0.1:8000/api/crdt-policy/incident-1 `
  -H "Authorization: Bearer $env:SYNC_API_TOKEN" `
  -H "Content-Type: application/json" `
  -d '{"fields":{"medical_logs":"ordered_list","triage.status":"multi_value_register"}}'
```

`ordered_list` fields must already contain a JSON array. `multi_value_register` fields may contain any JSON value. `GET /api/crdt-policy/{entity_id}` returns the policy version and typed metadata for edge clients. Add updates to `PatchDelta.crdt_updates`; `EdgeDevice.apply_action(..., crdt_updates=...)` accepts the same mapping. CRDT metadata is included in delta signatures when signing is enabled.

Each update includes its `policy_version`, `kind`, and full CRDT state. Use stable per-node replica IDs and monotonically increasing counters; retain local CRDT state across offline actions and queue retries. A stale policy version is rejected, so reload the policy and submit a refreshed delta with a new sync ID. Ordinary JSON fields continue through the existing reconciliation path, and changing a configured field without its CRDT update is rejected.

The policy is additive and immutable once a field is configured: field types cannot be changed or removed, and configured entities cannot be reinitialized through `POST /api/state`. CRDT states are stored separately from entity JSON; during sync, metadata updates commit atomically with entity state and audit writes. Existing databases receive empty CRDT tables and are unchanged until a field is explicitly configured. Policy registration is authenticated configuration, not an entity state transition in the audit log. An ordered list materializes as a JSON array. A multi-value register materializes as its sole value when one value remains, or as an array of concurrent values when there are multiple; clients must account for that shape on configured fields.

List tombstones and register causal metadata are retained indefinitely. Causal acknowledgements,
90-day replica retirement, and safe compaction are not implemented. Do not treat 90 days as an
enforced offline limit or enable time-based pruning; storage growth remains unbounded until a
causal-stability protocol is built and tested.

### Resource-aware worker scheduling

The worker can receive a `SyncContext` provider with network class, estimated bandwidth, and battery state. Without a provider, its existing five-item, priority-ordered batch behavior is unchanged. Constrained/metered links and low battery reduce batch size and serialized delta-byte budgets; the core does not read platform telemetry itself. If the highest-priority queued delta alone exceeds the payload budget, it is dispatched by itself and logged as oversized so it cannot starve.

## Docker pilot deployment

```powershell
python -m pip install -r requirements-server.txt
python scripts/bootstrap_secrets.py
docker compose up --build --scale server=2
```

Bootstrap writes secrets under `secrets/` (ignored by Git), including sample device credentials.
Protect and provision those files on their intended devices. Add one signing-key entry for every
permitted device before it connects. The deployment uses one PostgreSQL node, so it is a
single-database failure domain—not a highly available database cluster.

The hub and site gateways are exposed only through Caddy on ports 80/443:

- Hub: `https://hub.sync.local` or `https://inventory-hub.local`
- Site A gateway: `https://site-a.sync.local`
- Site B gateway: `https://site-b.sync.local`

Map these hostnames to the Docker host and install Caddy's local root CA certificate on each
client. See [DEPLOYMENT.md](./DEPLOYMENT.md) for Windows/Linux host mapping, certificate trust,
service token setup, SQLite migration, backup, and the explicit production limitations.

Configure each edge device to use its site's gateway URL and site-specific token. Gateways
persist accepted requests in their own SQLite WAL database, batch up to ten concurrent
device requests into one hub request, and flush smaller batches after 150 ms. The device
gets a sync success only after the hub returns its durable result; on transport failure
the device queue remains retryable and the gateway keeps its own queued copy.

For the pilot's device-failure RPO target, set `EDGE_REQUIRE_GATEWAY_REPLICA=true` on
each device. `EdgeDevice.apply_action()` waits for a durable gateway receipt before
returning success. If the receipt cannot be confirmed, the action is still saved in
the local queue but the method raises an error containing its delta ID; the UI/operator
must treat it as saved locally but not yet replicated and must not repeat the sale.

Example site-A terminal configuration (use the generated per-device secrets):

```powershell
$env:SYNC_SERVER_URL = "https://site-a.sync.local"
$env:SYNC_API_TOKEN_FILE = "secrets/site_a_device_01_service_token.txt"
$env:SYNC_NODE_KEYS_FILE = "secrets/site_a_device_01_node_key.json"
$env:EDGE_REQUIRE_GATEWAY_REPLICA = "true"
python cli_client/app.py --node-id site-a-device-01 --entity-id store-17-inventory
```

The hub registry must include a distinct valid signing key for every edge node. Rotate
the generated sample credentials before broad rollout.

This Compose topology is for integration testing on one Docker host. A real two-site
pilot must deploy each gateway on its respective site network, keep the gateway data
volume on durable storage, and connect to the hub over authenticated TLS/VPN. The
gateway protects requests already received by it; it cannot protect an edge-device
write that has not yet reached the gateway. With replica-before-ack enabled, a failed
gateway leaves the original device's local copy; a failed device leaves the gateway
copy. This is a single-failure guarantee and assumes both the gateway and device volumes
meet their durability requirements. Treat the requested sub-second/five-second recovery
and 150 ms reconciliation objectives as test targets, not guarantees.

## Tests

```powershell
python -m unittest discover -s tests -v
```

The deterministic fault matrix in `tests/test_sync_faults.py` uses scripted offline transitions, response loss, delay, duplicate delivery, and reconnect order without live network services or timing-dependent assertions.

## Data durability

- SQLite runs with WAL and full synchronization.
- Entity state, CRDT metadata, audit records, and sync idempotency records are persisted transactionally.
- Audit entries are linked by a per-entity SHA-256 chain and anchored to the entity's current audit head. `GlobalDatabase.verify_audit_chain()` detects modified, removed, or reordered entries.
- Use `GlobalDatabase.backup_to(destination)` for consistent backups.
- Restore requires stopping writers and replacing the database file with a verified backup.
- The audit chain is tamper-evident, not tamper-proof: a database administrator able to rewrite both the history and its head can recompute it. Anchor audit-head checkpoints outside the database when that threat is in scope.

### Explicit retention and compaction

No retention runs automatically. `EdgeBuffer.cleanup_retention(cutoff, dry_run=True)` reports eligible synced queue items and stale baselines; after reviewing the report, pass `dry_run=False` to delete them. The cutoff must be an ISO-8601 timestamp with timezone. Pending, in-flight, failed, and dead-letter items are protected, and baselines with unsynced work are retained. If a stale baseline is evicted, the edge device blocks edits for that entity until it loads a fresh authoritative baseline. Export dead-letter records before any separate manual disposition.

`GlobalDatabase.compact_storage(dry_run=True)` reports SQLite free pages and estimated reclaimable bytes. Use `dry_run=False` to run `VACUUM`; logical records remain intact. Audit history, sync idempotency records, and CRDT causal metadata are deliberately not pruned: the service has no external audit checkpoint, idempotency expiry contract, or all-replica causal-stability acknowledgement.

## Security

- Restrict CORS through `SYNC_ALLOWED_ORIGINS`.
- The Compose profile terminates HTTPS at Caddy using its private CA; devices must trust
  that CA and resolve the local service hostnames. No TLS is configured for direct API
  container access.
- Compose secrets are file-mounted and excluded from the Docker build context. On Windows,
  protect the secrets directory with NTFS permissions; on Linux, restrict access to the
  deployment account. Use BitLocker/LUKS and native mobile full-disk encryption for
  database volumes and device storage; application-level SQLCipher is not included.
- Do not commit API keys or database files.
- Rotate service credentials if they may have been exposed; current JWT signing uses a
  single shared HS256 key, so rotating it invalidates all outstanding service tokens.

## Operational endpoints

- `GET /api/health` - process liveness
- `GET /api/ready` - persistence readiness
- `GET /api/state/{entity_id}` - authoritative state
- `POST /api/state/{entity_id}` - initialize state
- `GET /api/crdt-policy/{entity_id}` - field policy and CRDT metadata
- `PUT /api/crdt-policy/{entity_id}` - add immutable field policies
- `POST /api/sync` - submit an edge delta
- `POST /api/sync/batch` - submit an ordered batch from a site gateway
- `GET /api/audit-logs` - transition history
- `GET /metrics` - Prometheus metrics; requires a service token with `metrics:read`
