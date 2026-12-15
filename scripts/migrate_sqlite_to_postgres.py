"""Copy a stopped SQLite server database into an empty PostgreSQL database."""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.postgres_database import PostgresDatabase


TABLES: Dict[str, Tuple[List[str], List[int]]] = {
    "entities": (
        [
            "entity_id", "version", "state_json", "created_at", "updated_at",
            "audit_head_hash", "audit_head_version",
        ],
        [2],
    ),
    "audit_logs": (
        [
            "log_id", "entity_id", "from_version", "to_version", "trigger_node_id",
            "was_conflict", "resolution_type", "notes", "created_at",
            "previous_hash", "chain_hash", "hash_version",
        ],
        [],
    ),
    "sync_results": (["sync_id", "response_json", "created_at"], [1]),
    "sync_fingerprints": (["sync_id", "fingerprint", "created_at"], []),
    "crdt_policies": (
        ["entity_id", "policy_version", "fields_json", "updated_at"],
        [2],
    ),
    "crdt_states": (
        ["entity_id", "field_path", "crdt_kind", "format_version", "state_json"],
        [4],
    ),
    "revoked_service_tokens": (
        ["token_id", "expires_at", "revoked_at"],
        [],
    ),
    "api_rate_limits": (["bucket_key", "window_start", "request_count"], []),
}


async def migrate(source_path: Path) -> Dict[str, int]:
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite source does not exist: {source_path}")
    uri = f"file:{source_path.resolve().as_posix()}?mode=ro"
    source = sqlite3.connect(uri, uri=True)
    source.row_factory = sqlite3.Row
    database = PostgresDatabase()
    copied: Dict[str, int] = {}
    try:
        await database.start()
        pool = database._require_pool()
        source_rows = {
            table: source.execute(
                f"SELECT {', '.join(columns)} FROM {table}"
            ).fetchall()
            for table, (columns, _) in TABLES.items()
        }
        async with pool.acquire() as connection:
            async with connection.transaction():
                for table in TABLES:
                    count = await connection.fetchval(f"SELECT count(*) FROM {table}")
                    if count:
                        raise RuntimeError(
                            f"PostgreSQL table {table} is not empty; refusing to merge."
                        )
                for table, (columns, json_columns) in TABLES.items():
                    if not source_rows[table]:
                        copied[table] = 0
                        continue
                    placeholders = []
                    for index in range(len(columns)):
                        placeholder = f"${index + 1}"
                        if index in json_columns:
                            placeholder += "::jsonb"
                        placeholders.append(placeholder)
                    query = (
                        f"INSERT INTO {table} ({', '.join(columns)}) "
                        f"VALUES ({', '.join(placeholders)})"
                    )
                    records = []
                    for row in source_rows[table]:
                        values = [row[column] for column in columns]
                        for index in json_columns:
                            value = values[index]
                            json.loads(value)
                        records.append(tuple(values))
                    await connection.executemany(query, records)
                    copied[table] = len(records)
        return copied
    finally:
        source.close()
        await database.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Copy a quiesced SQLite server DB to an empty PostgreSQL database. "
            "Back up both databases before running."
        )
    )
    parser.add_argument(
        "sqlite_database",
        nargs="?",
        default=str(ROOT / "global_state.db"),
    )
    args = parser.parse_args()
    try:
        copied = asyncio.run(migrate(Path(args.sqlite_database)))
    except Exception as exc:
        print(f"Migration failed; PostgreSQL transaction was rolled back: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"copied_rows": copied}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
