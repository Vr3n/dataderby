"""UTC time helpers shared by the local-only pipeline."""

from datetime import UTC, datetime

_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> datetime:
    """Return the current timezone-aware UTC instant."""
    return datetime.now(UTC)


def to_iso(value: datetime) -> str:
    """Format a timezone-aware instant as fixed-width UTC seconds.

    Raises:
        ValueError: If ``value`` is naive or not a datetime.
    """
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timestamp must be a timezone-aware datetime")
    return value.astimezone(UTC).strftime(_ISO_FORMAT)


def from_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp with an explicit offset or ``Z``.

    Returns the normalized timezone-aware UTC instant.

    Raises:
        ValueError: If the input is empty, naive, or not valid ISO-8601.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp must include a timezone offset or Z: {value!r}")
    return parsed.astimezone(UTC)
