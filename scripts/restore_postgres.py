"""Verify backup checksum and run a PostgreSQL restore drill via pg_restore."""

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from core.secrets import get_secret


def verify_checksum(archive_path: Path) -> None:
    checksum_path = archive_path.with_suffix(".dump.sha256")
    if not checksum_path.exists():
        raise FileNotFoundError(f"Missing checksum file: {checksum_path}")
    expected = checksum_path.read_text(encoding="utf-8").strip().split()[0]
    digest = hashlib.sha256()
    with archive_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected:
        raise ValueError(f"Checksum mismatch for {archive_path}: expected {expected}, got {actual}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify and restore a PostgreSQL backup archive.")
    parser.add_argument("archive", help="Path to .dump backup file")
    parser.add_argument("--host", default=os.environ.get("PGHOST", "127.0.0.1"))
    parser.add_argument("--port", default=os.environ.get("PGPORT", "5432"))
    parser.add_argument("--target-db", required=True, help="Target database name for restore")
    parser.add_argument("--user", default=os.environ.get("PGUSER", "edge_sync"))
    parser.add_argument("--clean", action="store_true", help="Drop existing objects before restore")
    args = parser.parse_args()

    archive_path = Path(args.archive)
    verify_checksum(archive_path)

    env = os.environ.copy()
    password = get_secret("PG_PASSWORD")
    if password:
        env["PGPASSWORD"] = password

    cmd = [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "-h",
        str(args.host),
        "-p",
        str(args.port),
        "-U",
        str(args.user),
        "-d",
        str(args.target_db),
    ]
    if args.clean:
        cmd.extend(["--clean", "--if-exists"])
    cmd.append(str(archive_path))
    subprocess.run(cmd, env=env, check=True)

    verify_cmd = [
        "psql",
        "-h",
        str(args.host),
        "-p",
        str(args.port),
        "-U",
        str(args.user),
        "-d",
        str(args.target_db),
        "-c",
        "SELECT COUNT(*) AS entity_count FROM entities; SELECT COUNT(*) AS audit_count FROM audit_logs;",
    ]
    subprocess.run(verify_cmd, env=env, check=True)
    print(f"Restore drill succeeded for {archive_path} into database '{args.target_db}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
