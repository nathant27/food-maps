"""How stored instants are written into API responses."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def utc_iso(value: Optional[datetime]) -> Optional[str]:
    """Serialize a stored instant as ISO-8601 UTC ending in "Z".

    Listing times are naive UTC in MySQL. isoformat() alone leaves the zone
    off, and browsers read a zoneless time as local, so a +2h pickup window
    displayed as +2h plus the viewer's UTC offset (+9h in US Mountain time).

    Not for listing expiration_date: most of those are calendar days stored
    at midnight (Nouri and bulk imports write YYYY-MM-DD), and as a UTC
    instant they would show as the previous day across the US.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace("+00:00", "Z")
