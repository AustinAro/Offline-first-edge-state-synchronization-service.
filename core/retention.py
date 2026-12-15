"""Shared validation for explicit retention cutoffs and 90-day replica retirement."""

from datetime import datetime, timedelta, timezone
from typing import Optional

CRDT_REPLICA_RETENTION_DAYS = 90


def normalize_retention_cutoff(cutoff: str) -> str:
    """Validate an ISO-8601 cutoff with timezone and normalize it to UTC."""
    if not isinstance(cutoff, str):
        raise ValueError("cutoff must be an ISO-8601 timestamp string")
    try:
        parsed = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("cutoff must be an ISO-8601 timestamp string") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("cutoff must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def retention_cutoff_iso(
    retention_days: int = CRDT_REPLICA_RETENTION_DAYS,
    now: Optional[datetime] = None,
) -> str:
    """Return the UTC ISO-8601 cutoff timestamp for replica retirement."""
    if not 1 <= retention_days <= CRDT_REPLICA_RETENTION_DAYS:
        raise ValueError(
            f"retention_days must be between 1 and {CRDT_REPLICA_RETENTION_DAYS}"
        )
    reference = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    return (reference - timedelta(days=retention_days)).isoformat()


def is_replica_expired(
    last_seen_at: str,
    retention_days: int = CRDT_REPLICA_RETENTION_DAYS,
    now: Optional[datetime] = None,
) -> bool:
    """Return True when a replica has exceeded the offline retention window."""
    normalized_last_seen = normalize_retention_cutoff(last_seen_at)
    cutoff = retention_cutoff_iso(retention_days=retention_days, now=now)
    return normalized_last_seen < cutoff
