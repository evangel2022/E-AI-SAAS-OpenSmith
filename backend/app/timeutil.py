"""UTC timestamp helpers.  The server stores UTC and serialises ``...Z``."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso(value: datetime | None) -> str | None:
    """Serialise a datetime as UTC ISO-8601 with a trailing ``Z``."""

    if value is None:
        return None
    dt = ensure_utc(value)
    return dt.isoformat().replace("+00:00", "Z")


def parse_iso(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp; naive values are interpreted as UTC."""

    if isinstance(value, datetime):
        return ensure_utc(value)
    text_value = (value or "").strip()
    if not text_value:
        raise ValueError("empty timestamp")
    if text_value.endswith(("Z", "z")):
        text_value = text_value[:-1] + "+00:00"
    dt = datetime.fromisoformat(text_value)
    return ensure_utc(dt)


def duration_ms(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds() * 1000.0, 3)


def live_or_duration_ms(
    start: datetime | None, end: datetime | None, *, terminal: bool, now: datetime | None = None
) -> float | None:
    """Duration used in read responses.

    Terminal runs use ``end_time - start_time`` (null if either is missing).
    Non-terminal runs report live elapsed time since ``start_time``.
    """

    if start is None:
        return None
    if end is not None:
        return round((end - start).total_seconds() * 1000.0, 3)
    if terminal:
        return None
    now = now or utcnow()
    return round((ensure_utc(now) - ensure_utc(start)).total_seconds() * 1000.0, 3)
