"""Numbers on a person's own dashboards, counted from their real listings.

A claim moves pending_confirmation -> claimed. Nothing in the app marks a
pickup as done (the pickup photo step that sets "completed" is switched off),
so a confirmed claim counts as completed once its pickup time has passed.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

CONFIRMED_STATUSES = ("claimed", "completed", "picked_up")
CLAIM_STATUSES = ("pending_confirmation",) + CONFIRMED_STATUSES
POUND_UNITS = {"lb", "lbs", "pound", "pounds"}
MEALS_PER_POUND = 3.5
# Claimed listings typed in while trying the site out, by exact lowercase title.
# They stay in the database but are left out of the home page totals.
TEST_LISTING_TITLES = (
    "adsfasdf", "as", "asdf", "asdfasd", "asdfasdf", "asdfasdfjlsdfjasdl;kfj", "item1",
    "teastasdf", "test", "test1212", "test2", "test234", "test636",
)


def status_of(item) -> str:
    return str(getattr(item, "status", None) or "").strip().lower()


def listing_deadline_passed(item) -> bool:
    """True once the pickup window or the expiration date is over (naive = UTC)."""
    now_ts = datetime.now(timezone.utc).timestamp()
    for value in (getattr(item, "pickup_window_end", None), getattr(item, "expiration_date", None)):
        if not value:
            continue
        try:
            raw = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            ts = raw.replace(tzinfo=timezone.utc).timestamp() if raw.tzinfo is None else raw.timestamp()
            if ts <= now_ts:
                return True
        except Exception:
            continue
    return False


def listing_status(item) -> str:
    """Status as the donor should see it: unclaimed food past its time is expired."""
    status = status_of(item) or "available"
    if status == "available" and listing_deadline_passed(item):
        return "expired"
    return status


def claim_status(item) -> Optional[str]:
    """pending_confirmation, active or completed; None when it isn't a claim."""
    status = status_of(item)
    if status == "pending_confirmation":
        return status
    if status == "claimed":
        return "completed" if listing_deadline_passed(item) else "active"
    if status in CONFIRMED_STATUSES:
        return "completed"
    return None


def listing_pounds(item) -> float:
    qty = float(getattr(item, "qty", None) or 0)
    if str(getattr(item, "unit", None) or "").strip().lower() in POUND_UNITS:
        return qty
    weight_kg = getattr(item, "est_weight_kg", None)
    if weight_kg:
        return float(weight_kg) * 2.20462
    return qty * 0.5


def estimated_meals(items: Iterable) -> int:
    return int(sum(listing_pounds(item) for item in items) * MEALS_PER_POUND)


def donor_summary(listings: List) -> dict:
    confirmed = [item for item in listings if status_of(item) in CONFIRMED_STATUSES]
    return {
        "active_listings": sum(1 for item in listings if listing_status(item) == "available"),
        "total_claims": len(confirmed),
        "meals_shared": estimated_meals(confirmed),
    }


def recipient_summary(claims: List) -> dict:
    completed = [item for item in claims if claim_status(item) == "completed"]
    return {
        "active_claims": sum(1 for item in claims if claim_status(item) in ("pending_confirmation", "active")),
        "completed_claims": len(completed),
        "meals_received": estimated_meals(completed),
    }


def donation_streaks(times: Iterable[Optional[datetime]], tz: ZoneInfo) -> Tuple[int, int]:
    """(current, longest) runs of consecutive days with a donation, on tz's calendar.

    The current run still counts if the last donation was yesterday.
    """
    def local_day(value: datetime) -> date:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(tz).date()

    days = sorted({local_day(value) for value in times if value})
    longest = run = 0
    previous = None
    for day in days:
        run = run + 1 if previous and day - previous == timedelta(days=1) else 1
        longest = max(longest, run)
        previous = day
    today = datetime.now(tz).date()
    current = run if previous and today - previous <= timedelta(days=1) else 0
    return current, longest


def earned_badges(listings: List, longest_streak: int) -> List[str]:
    """Badge ids earned over all time."""
    total = len(listings)
    meals = donor_summary(listings)["meals_shared"]
    rules = (
        ("first_donation", total >= 1),
        ("ten_donations", total >= 10),
        ("hundred_meals", meals >= 100),
        ("streak_7", longest_streak >= 7),
        ("fifty_donations", total >= 50),
        ("hundred_donations", total >= 100),
    )
    return [badge for badge, earned in rules if earned]
