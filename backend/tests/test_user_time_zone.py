"""Times people type are read on their own clock; times shown use theirs too.

Stored times are naive UTC. Nouri used to save "pickup until 6 PM" as 6 PM
UTC (10 AM in California), the bulk CSV upload ended pickup at midnight UTC
of the best-by day (the afternoon before), the edit form's best-by time
showed hours late, and recipient alerts printed the UTC clock time.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

from backend.app import serialize_listing  # noqa: E402
from backend.models import (  # noqa: E402
    Base,
    FoodCategory,
    FoodResource,
    PerishabilityLevel,
    User,
    UserRole,
)
from backend.timefmt import (  # noqa: E402
    best_by_iso,
    end_of_local_day_utc,
    local_time_to_utc_iso,
    set_request_zone,
    zone,
)

LA = zone("America/Los_Angeles")


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture()
def donor(session_factory):
    db = session_factory()
    user = User(email="donor@example.com", name="donor", role=UserRole.DONOR,
                password_hash="x", created_at=datetime.utcnow())
    db.add(user)
    db.commit()
    db.refresh(user)
    db.close()
    return user


@pytest.fixture(autouse=True)
def _reset_zone():
    set_request_zone(None)
    yield
    set_request_zone(None)


def _listing(session_factory, donor, **times):
    db = session_factory()
    row = FoodResource(
        donor_id=donor.id, title="Apples", category=FoodCategory("produce"), qty=1, unit="box",
        perishability=PerishabilityLevel("low"), address="1 Main St", coords_lat=37.0,
        coords_lng=-122.0, status="available", created_at=datetime(2030, 12, 10, 18, 0), **times,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    db.close()
    return row


def test_zone_falls_back_to_pacific():
    assert zone(None).key == "America/Los_Angeles"
    assert zone("Not/AZone").key == "America/Los_Angeles"
    assert zone("../../etc/passwd").key == "America/Los_Angeles"
    assert zone("America/Denver").key == "America/Denver"


def test_zoneless_typed_time_is_read_as_local():
    assert local_time_to_utc_iso("2030-12-10T18:00:00", LA) == "2030-12-11T02:00:00Z"
    assert local_time_to_utc_iso("2030-12-10 18:00", LA) == "2030-12-11T02:00:00Z"
    # Already zoned, date-only and non-strings pass through.
    assert local_time_to_utc_iso("2030-12-10T18:00:00-05:00", LA) == "2030-12-10T18:00:00-05:00"
    assert local_time_to_utc_iso("2030-12-10T18:00:00Z", LA) == "2030-12-10T18:00:00Z"
    assert local_time_to_utc_iso("2030-12-10", LA) == "2030-12-10"
    assert local_time_to_utc_iso(None, LA) is None


def test_best_by_keeps_calendar_days_and_marks_times():
    assert best_by_iso(None) is None
    assert best_by_iso(datetime(2030, 12, 15)) == "2030-12-15T00:00:00"
    assert best_by_iso(datetime(2030, 12, 10, 21, 6)) == "2030-12-10T21:06:00Z"


def test_edited_listing_best_by_time_is_marked_utc(session_factory, donor):
    # The edit form saves the pickup end as the best-by time too.
    row = _listing(session_factory, donor, pickup_window_end=datetime(2030, 12, 10, 21, 6),
                   expiration_date=datetime(2030, 12, 10, 21, 6))
    out = serialize_listing(row, include_donor=False)
    assert out["pickup_window_end"] == "2030-12-10T21:06:00Z"
    assert out["expiration_date"] == "2030-12-10T21:06:00Z"


def test_nouri_pickup_time_is_saved_on_the_donors_clock(session_factory, donor):
    from backend.ai.tools import execute_tool

    row = _listing(session_factory, donor, pickup_window_end=datetime(2030, 12, 10, 20, 0))
    set_request_zone("America/Los_Angeles")
    with patch("backend.app.SessionLocal", session_factory):
        result = asyncio.run(execute_tool("update_food_listing", {
            "user_id": str(donor.id), "listing_id": row.id,
            "pickup_by": "2030-12-10T18:00:00",  # "until 6 PM", no offset
        }))
    assert not result.get("error"), result
    db = session_factory()
    stored = db.query(FoodResource).filter(FoodResource.id == row.id).one().pickup_window_end
    db.close()
    assert stored == datetime(2030, 12, 11, 2, 0)  # 6 PM Pacific


def test_nested_listing_pickup_times_are_converted():
    from backend.ai.tools import _pickup_times_to_utc

    set_request_zone("America/Denver")
    out = _pickup_times_to_utc({
        "user_id": "1",
        "pickup_window_end": "2030-12-10T18:00",
        "listings": [{"title": "a", "pickup_window_start": "2030-12-10T09:00:00"}, "junk"],
    })
    assert out["pickup_window_end"] == "2030-12-11T01:00:00Z"
    assert out["listings"][0]["pickup_window_start"] == "2030-12-10T16:00:00Z"
    assert out["listings"][1] == "junk"


@pytest.mark.parametrize("tz, expected_end", [
    (None, datetime(2030, 12, 16, 7, 59, 59)),                       # Pacific default
    (zone("America/New_York"), datetime(2030, 12, 16, 4, 59, 59)),
])
def test_bulk_upload_pickup_ends_at_end_of_best_by_day(session_factory, donor, tz, expected_end):
    from backend.ai.bulk_mysql import insert_bulk_listing_mysql

    with patch("backend.app.SessionLocal", session_factory):
        inserted = insert_bulk_listing_mysql(
            {"user_id": donor.id, "title": "Bread", "category": "bakery",
             "expiry_date": "2030-12-15", "location": "1 Main St"},
            tz=tz,
        )
    db = session_factory()
    row = db.query(FoodResource).filter(FoodResource.id == inserted["id"]).one()
    db.close()
    assert row.expiration_date == datetime(2030, 12, 15)
    assert row.pickup_window_end == expected_end


def test_end_of_local_day_utc():
    assert end_of_local_day_utc(datetime(2030, 7, 4), LA) == datetime(2030, 7, 5, 6, 59, 59)


def test_recipient_alert_prints_pacific_time():
    from types import SimpleNamespace

    from backend.ai.notifications import _template_en, _template_es

    food = SimpleNamespace(title="Apples", address="1 Main St, Alameda",
                           pickup_window_end=datetime(2026, 12, 10, 19, 57))
    assert "Pickup by Thu 11:57 AM." in _template_en("Sam", food, "Ana")
    assert "Recoger antes de Thu 11:57 AM." in _template_es("Sam", food, "Ana")


def test_prompt_gives_the_users_local_time():
    from backend.ai.ai_engine import _build_system_prompt

    set_request_zone("America/Denver")
    prompt = _build_system_prompt({})
    assert "America/Denver" in prompt
    assert "UTC-07:00" in prompt
    assert "T18:00:00-07:00" in prompt
