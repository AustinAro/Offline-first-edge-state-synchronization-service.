# Self-hosted pilot deployment

This deployment is a hardened pilot baseline for two field sites. It is not a
high-availability or compliance-certified production platform.

## What Compose runs

- One PostgreSQL 18 instance for authoritative state. It is a single point of failure.
- Two or more FastAPI hub containers (`docker compose up --scale server=2`).
- One SQLite-WAL site gateway for each site.
- Caddy with an internal CA on ports 80 and 443.
- Named persistent volumes for PostgreSQL, gateway queues, and Caddy's CA data.

The API scales horizontally; the Compose PostgreSQL service does not. Run only one
container per gateway database volume. Do not mount a gateway SQLite volume on
multiple gateway processes or hosts.

## First start

Install Docker Desktop with the Compose plugin on Windows, or Docker Engine and
Compose on Linux. From the repository root:

```powershell
python -m pip install -r requirements-server.txt
python scripts/bootstrap_secrets.py
docker compose up --build --scale server=2 -d
docker compose ps
```

The bootstrap command refuses to overwrite a non-empty `secrets/` directory. It
creates PostgreSQL credentials, JWT signing material, two hub-forwarding tokens,
and initial sample credentials for `site-a-device-01` and `site-b-device-01`.
Store and provision each device's token and signing-key JSON securely. Add a unique
HMAC key and service token for every real device before rollout. Keep `secrets/`
out of source control and restrict host filesystem permissions.

To issue another service token, set `SYNC_TOKEN_SIGNING_KEY_FILE` to the signing-key
file and run `scripts/issue_service_token.py` with the subject, site, scopes, and
TTL. The command prints the bearer token; capture it directly into a protected
secret file and do not paste it into tickets or logs. Tokens expire after at most
120 days. The starter hub/device tokens expire after 30 days.

## Names and private TLS

The services are exposed through Caddy, not directly on host ports 8000/8001/8002.
Configure local DNS or a hosts file with:

```text
127.0.0.1 hub.sync.local inventory-hub.local site-a.sync.local site-b.sync.local
```

For a remote host, replace `127.0.0.1` with its private address and restrict the
firewall to the intended client networks. Do not expose the hub or gateways directly.

Caddy provisions certificates from its private local CA. Export only the CA root
certificate from the Caddy data volume, verify the transfer, and install it as a
trusted root on every client. For example, on Windows:

```powershell
$container = docker compose ps -q caddy
docker cp "${container}:/data/caddy/pki/authorities/local/root.crt" .\caddy-root.crt
certutil -addstore -f Root .\caddy-root.crt
```

On Linux, install the verified root certificate into the operating system trust
store. On mobile devices, distribute the root and hostname configuration through
the organization's device-management process. Protect Caddy's data volume: it
contains the private CA key. The local CA is appropriate for a controlled private
pilot, not as a publicly trusted certificate authority.

## Edge device configuration

Use the gateway URL for that device's site, a device-scoped JWT, and that device's
node-key JSON. Configure the files through the deployment platform's secret
mechanism, for example:

```powershell
$env:SYNC_SERVER_URL = "https://site-a.sync.local"
$env:SYNC_API_TOKEN_FILE = "C:\protected\site_a_device_token.txt"
$env:SYNC_NODE_KEYS_FILE = "C:\protected\site_a_node_keys.json"
$env:EDGE_REQUIRE_GATEWAY_REPLICA = "true"
python cli_client/app.py --node-id site-a-device-01 --entity-id store-17-inventory
```

The gateway accepts only tokens scoped to its `SITE_ID`; the hub-forwarding token
is separate. The hub checks signed delta content against its node-key registry.
The same HMAC key must be provisioned to the matching edge client and hub registry.
Use a unique key per device and keep only that device's key entry on the device.

`EDGE_REQUIRE_GATEWAY_REPLICA=true` delays success until the gateway has durably
accepted the delta. This protects against one device failing after gateway receipt;
it does not protect against simultaneous device and gateway loss, loss of a site's
storage, or hub/database loss. Use durable storage and tested backups at each layer.

## SQLite to PostgreSQL migration

The migration utility copies existing server SQLite entities, audit-chain fields,
sync idempotency records, CRDT policies/states, revoked-token records, and rate
limit rows to an **empty** PostgreSQL database in one transaction. It refuses to
merge into a non-empty target. Stop all SQLite writers and take verified backups
of both databases before migration.

1. Bootstrap secrets and start PostgreSQL only:

   ```powershell
   docker compose up -d postgres
   ```

2. Run the migrator from the server image, mounting the source database read-only:

   ```powershell
   $source = (Resolve-Path .\global_state.db).Path
   docker compose run --rm --no-deps `
     --volume "${source}:/migration/global_state.db:ro" `
     server python scripts/migrate_sqlite_to_postgres.py /migration/global_state.db
   ```

3. Verify the reported row counts and application state, then start the hub:

   ```powershell
   docker compose up --build --scale server=2 -d
   ```

The migration utility has not been integration-tested against a live PostgreSQL
instance in this environment. Test it against a disposable copy and verify audit
chains before migrating valuable production data.

## Operations

- `GET /api/health` is liveness; `GET /api/ready` checks persistence.
- `GET /metrics` is protected by a `metrics:read` service token. Start the optional
  monitoring stack with `docker compose --profile monitoring up -d` (Prometheus +
  OpenTelemetry collector in `config/prometheus.yml` and `config/otel-collector.yaml`).
- Set `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317` to export OTLP traces.
- `SYNC_RATE_LIMIT_PER_MINUTE` sets the per-node fixed-window sync limit (default 120).
- Reconciliation behavior is in `config/reconciliation-policy.json`. Compose selects
  deterministic evaluation; edit and validate the policy before rollout. `agent` mode
  is optional and its generated merge still requires application-level validation.
- Backups and restore drills: run `python scripts/backup_postgres.py` to create
  SHA-256 checksummed `pg_dump` archives and `python scripts/restore_postgres.py` to
  verify and test restores into a target database. Schedule off-host encrypted storage
  before using valuable operational data.
- Load testing: run `python scripts/load_test.py --url https://hub.sync.local --insecure`
  (or point at a gateway) to benchmark `/api/sync` throughput and p50/p95/p99 latency.
- CRDT 90-day retention and compaction: replicas are tracked per entity, retired after
  90 days of inactivity, and causally stable tombstones / retired replica contexts can
  be compacted via `POST /api/crdt-ack/{entity_id}` and `POST /api/crdt-compact/{entity_id}`.

## Security and known limitations

- Transport encryption is provided by Caddy inside the private network. Direct
  container-to-container PostgreSQL and gateway-to-hub traffic uses the isolated
  Compose network; it is not separately TLS-encrypted.
- Application-level database encryption is not included. Use BitLocker, LUKS, and
  the operating system's native mobile full-disk encryption for persistent volumes
  and devices. Protect backups equivalently.
- Overlapping JWT key rotation is supported via `SYNC_TOKEN_SIGNING_KEYS` /
  `SYNC_TOKEN_SIGNING_KEYS_FILE` (`{"active": "<kid>", "keys": {...}}`) with `kid`
  headers, falling back to `SYNC_TOKEN_SIGNING_KEY`. Centralized Vault/KMS and OIDC/SSO
  are not included.
- Compose secrets are file-mounted Docker secrets, not a centralized Vault/KMS.
- PostgreSQL high availability, point-in-time recovery, multi-region disaster recovery,
  and production security certification are not provided by this single-node Compose
  profile.
- Do not use this pilot for regulated personal, medical, payment-card, or other
  sensitive data without a separate threat model, security review, and compliance work.
