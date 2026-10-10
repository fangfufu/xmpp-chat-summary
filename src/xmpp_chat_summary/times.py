"""Parsing of human-friendly time ranges used by the CLI."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_RELATIVE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\s*(ago)?\s*$",
    re.IGNORECASE,
)
_UNITS = {
    "second": 1,
    "sec": 1,
    "minute": 60,
    "min": 60,
    "hour": 3600,
    "hr": 3600,
    "day": 86400,
    "week": 604800,
}


def _singular(unit: str) -> str:
    unit = unit.lower().rstrip("s")
    if unit == "mins":
        unit = "min"
    if unit == "secs":
        unit = "sec"
    if unit == "hrs":
        unit = "hr"
    if unit == "hours" or unit == "hour":
        return "hour"
    if unit == "days" or unit == "day":
        return "day"
    if unit == "weeks" or unit == "week":
        return "week"
    if unit == "minutes" or unit == "minute":
        return "minute"
    return unit


def parse_time(value: str, now: datetime | None = None) -> datetime:
    """Parse an absolute or relative time expression into a UTC datetime."""
    now = now or datetime.now(timezone.utc)
    text = value.strip()
    lowered = text.lower()
    if lowered == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if lowered == "now":
        return now
    if lowered == "yesterday":
        start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start_of_today - timedelta(days=1)
    match = _RELATIVE_RE.match(text)
    if match:
        amount = float(match.group(1))
        unit = _singular(match.group(2))
        return now - timedelta(seconds=amount * _UNITS[unit])
    parsed = _parse_iso(text, now)
    if parsed is None:
        raise ValueError(
            f"Cannot parse time expression: {value!r} "
            "(use ISO format, 'yesterday', 'today', or 'N hours ago')"
        )
    return parsed


def _parse_iso(text: str, now: datetime) -> datetime | None:
    for candidate in (text, text.replace(" ", "T")):
        try:
            value = datetime.fromisoformat(candidate)
            break
        except ValueError:
            continue
    else:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_time_range(
    since: str | None = None,
    until: str | None = None,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Resolve CLI ``--since`` / ``--until`` into a UTC ``(since, until)`` pair."""
    now = now or datetime.now(timezone.utc)
    since_dt = parse_time(since, now) if since else now - timedelta(hours=24)
    until_dt = parse_time(until, now) if until else now
    if since_dt > until_dt:
        raise ValueError(f"since ({since_dt}) is after until ({until_dt})")
    return since_dt, until_dt
