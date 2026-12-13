# Technology Stack

## Runtime and Dependencies

| Technology | Version constraint | Purpose |
|---|---|---|
| Python | CI runs 3.12 | Application runtime |
| FastAPI | `>=0.115.0` | HTTP API |
| Uvicorn | `>=0.30.0` | ASGI server |
| Pydantic | `>=2.9.0` | Request and domain model validation |
| SQLite | Python standard library | Edge queue and server persistence |
| HTTPX | `>=0.28.0` | Edge-to-server HTTP transport |
| Streamlit | `>=1.30.0` | Web dashboard |
| Rich | `>=13.0.0` | Terminal interface |
| Google GenAI | `>=0.2.0` | Optional Gemini reconciliation |

`requirements.txt` contains minimum versions rather than a fully locked dependency set. It also includes packages used by the report, presentation, and diagram-generation scripts.

## Infrastructure and Validation

| Tool | Purpose |
|---|---|
| Docker / Docker Compose | Containerized local deployment |
| GitHub Actions | Windows CI; installs Python dependencies and runs `unittest` |
| Python `unittest` | Unit and end-to-end tests |

## Configuration

| Variable | Purpose | Required |
|---|---|---|
| `ENVIRONMENT` | Enables production security behavior | Yes in production |
| `SYNC_API_TOKEN` | Bearer authentication for protected API operations | Yes in production |
| `SYNC_ALLOWED_ORIGINS` | Allowed dashboard origins | Recommended |
| `SERVER_DB_PATH` | Server SQLite database path | No |
| `EDGE_DB_PATH` | Default edge SQLite database path | No |
| `GEMINI_API_KEY` | Enables optional Gemini reconciliation | No |
