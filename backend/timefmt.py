"""How stored instants are written into API responses, and whose clock they mean.

Times are stored as naive UTC. People type and read local times, so anything
that turns one into the other needs a time zone: the browser's when the
request sends one, otherwise the platform's (the service is Bay Area based).
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from datetime import datetime, time, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_ZONE_NAME = "America/Los_Angeles"

# The browser time zone of the request being served (set by the Nouri routes).
_request_zone_name: ContextVar[Optional[str]] = ContextVar("request_zone_name", default=None)

_ZONELESS_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$")


def utc_iso(value: Optional[datetime]) -> Optional[str]:
    """Serialize a stored instant as ISO-8601 UTC ending in "Z".

    Listing times are naive UTC in MySQL. isoformat() alone leaves the zone
    off, and browsers read a zoneless time as local, so a +2h pickup window
    displayed as +2h plus the viewer's UTC offset (+9h in US Mountain time).
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def best_by_iso(value: Optional[datetime]) -> Optional[str]:
    """Serialize a listing's expiration_date.

    Most are calendar days stored at midnight (Nouri and bulk imports write
    YYYY-MM-DD); those stay zoneless so every viewer sees that day, not the
    evening before. One with a time of day (the edit form saves the pickup
    end there) is an instant, so it is marked UTC like the pickup times.
    """
    if value is None:
        return None
    if value.tzinfo is None and value.time() == time(0, 0):
        return value.isoformat()
    return utc_iso(value)


def zone(name: Optional[str] = None) -> ZoneInfo:
    """The named IANA zone, or the platform default when missing or unknown."""
    if name:
        try:
            return ZoneInfo(str(name).strip())
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return ZoneInfo(DEFAULT_ZONE_NAME)


def set_request_zone(name: Optional[str]) -> None:
    _request_zone_name.set(name)


def request_zone() -> ZoneInfo:
    return zone(_request_zone_name.get())


def local_time_to_utc_iso(value, tz: ZoneInfo):
    """Read a zoneless date-time string as local time in tz; return it as UTC.

    Anything else (already zoned, date only, not a string) is returned as is.
    """
    if not isinstance(value, str) or not _ZONELESS_DATETIME.match(value.strip()):
        return value
    local = datetime.fromisoformat(value.strip().replace(" ", "T")).replace(tzinfo=tz)
    return utc_iso(local)


def end_of_local_day_utc(day: datetime, tz: ZoneInfo) -> datetime:
    """Naive UTC instant for 23:59:59 on day's calendar date in tz."""
    local = datetime.combine(day.date(), time(23, 59, 59), tzinfo=tz)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def local_display(value: datetime, tz: ZoneInfo, fmt: str) -> str:
    """Format a stored naive-UTC instant on tz's clock."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz).strftime(fmt)
