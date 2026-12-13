"""Shared validation for explicit retention cutoffs."""

from datetime import datetime, timezone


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
