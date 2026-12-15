"""Create checksummed PostgreSQL backups via pg_dump and prune old archives."""

import argparse
import hashlib
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from core.secrets import get_secret


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prune_old_backups(output_dir: Path, retain_count: int) -> list[Path]:
    archives = sorted(output_dir.glob("edge_sync_*.dump"), reverse=True)
    removed: list[Path] = []
    for old_archive in archives[retain_count:]:
        checksum = old_archive.with_suffix(".dump.sha256")
        old_archive.unlink(missing_ok=True)
        checksum.unlink(missing_ok=True)
        removed.append(old_archive)
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a checksummed PostgreSQL backup.")
    parser.add_argument("--output-dir", default="backups", help="Directory for .dump archives")
    parser.add_argument("--retain-count", type=int, default=14, help="Number of archives to keep")
    parser.add_argument("--host", default=os.environ.get("PGHOST", "127.0.0.1"))
    parser.add_argument("--port", default=os.environ.get("PGPORT", "5432"))
    parser.add_argument("--database", default=os.environ.get("PGDATABASE", "edge_sync"))
    parser.add_argument("--user", default=os.environ.get("PGUSER", "edge_sync"))
    args = parser.parse_args()

    if args.retain_count < 1:
        parser.error("--retain-count must be at least 1")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_path = output_dir / f"edge_sync_{stamp}.dump"

    env = os.environ.copy()
    password = get_secret("PG_PASSWORD")
    if password:
        env["PGPASSWORD"] = password

    cmd = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "-h",
        str(args.host),
        "-p",
        str(args.port),
        "-U",
        str(args.user),
        "-d",
        str(args.database),
        "-f",
        str(archive_path),
    ]
    subprocess.run(cmd, env=env, check=True)
    checksum = sha256_file(archive_path)
    checksum_path = archive_path.with_suffix(".dump.sha256")
    checksum_path.write_text(f"{checksum}  {archive_path.name}\n", encoding="utf-8")
    removed = prune_old_backups(output_dir, args.retain_count)
    print(f"Backup written: {archive_path} (sha256={checksum})")
    if removed:
        print(f"Pruned {len(removed)} older archive(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
