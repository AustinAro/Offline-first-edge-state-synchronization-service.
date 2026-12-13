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
| `GEMINI_API_KEY` | No | Optional Gemini reconciliation provider |

Development mode intentionally allows local mutation for demos. Production mode requires `SYNC_API_TOKEN` and denies reset operations.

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
- Use `GlobalDatabase.backup_to(destination)` for consistent backups.
- Restore requires stopping writers and replacing the database file with a verified backup.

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
