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
| `SYNC_API_TOKEN` | Yes | Bearer token for mutation and sync endpoints |
| `SYNC_ALLOWED_ORIGINS` | Recommended | Comma-separated dashboard origins |
| `SYNC_NODE_KEYS` | Yes when signed sync is enabled | JSON node-ID to active/retained signing-key registry |
| `SYNC_REQUIRE_SIGNED_DELTAS` | No | Require signed sync requests outside production |
| `SERVER_DB_PATH` | No | Server SQLite database path |
| `EDGE_DB_PATH` | No | Default edge SQLite database path |
| `GEMINI_API_KEY` | No | Optional Gemini reconciliation provider |

Development mode intentionally allows local mutation for demos. Production mode requires `SYNC_API_TOKEN` and denies reset operations.

### Signed edge mutations

When signed deltas are enabled, each edge node signs its complete delta with HMAC-SHA-256 before storing it in the offline queue. The server verifies the signature before recording an idempotency fingerprint or changing state. Signatures detect queued-payload modification; they do not replace HTTPS, bearer authentication, or hardware-backed key storage.

Generate a distinct high-entropy key for each node (at least 32 random bytes), base64-encode it, and provide the active key ID plus retained keys through `SYNC_NODE_KEYS`. The value is JSON in this shape:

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

## Docker

```powershell
$env:SYNC_API_TOKEN="replace-with-a-strong-random-token"
docker compose up --build
```

## Tests

```powershell
python -m unittest discover -s tests -v
```

## Data durability

- SQLite runs with WAL and full synchronization.
- Entity state, audit records, and sync idempotency records are persisted transactionally.
- Audit entries are linked by a per-entity SHA-256 chain and anchored to the entity's current audit head. `GlobalDatabase.verify_audit_chain()` detects modified, removed, or reordered entries.
- Use `GlobalDatabase.backup_to(destination)` for consistent backups.
- Restore requires stopping writers and replacing the database file with a verified backup.
- The audit chain is tamper-evident, not tamper-proof: a database administrator able to rewrite both the history and its head can recompute it. Anchor audit-head checkpoints outside the database when that threat is in scope.

## Security

- Restrict CORS through `SYNC_ALLOWED_ORIGINS`.
- Use HTTPS and secrets management at deployment.
- Do not commit API keys or database files.
- Rotate the bearer token if it may have been exposed.

## Operational endpoints

- `GET /api/health` - process liveness
- `GET /api/ready` - persistence readiness
- `GET /api/state/{entity_id}` - authoritative state
- `POST /api/state/{entity_id}` - initialize state
- `POST /api/sync` - submit an edge delta
- `GET /api/audit-logs` - transition history
