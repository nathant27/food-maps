"""Listing times reach browsers marked as UTC; best-by dates stay calendar days.

Times are stored as naive UTC. Sent without a zone, browsers read them as
local time, so a pickup window ending 2 hours from now showed as 9 hours from
now in US Mountain time (10 in Pacific). Best-by dates are mostly calendar
days stored at midnight, so marking those UTC would show the previous day.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

from backend.app import app  # noqa: E402
from backend.db import get_db  # noqa: E402
from backend.models import (  # noqa: E402
    Base,
    FoodCategory,
    FoodResource,
    PerishabilityLevel,
    User,
    UserRole,
)
from backend.timefmt import utc_iso  # noqa: E402

BEST_BY = datetime(2030, 12, 15)  # a calendar day, as Nouri and bulk import store it


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture()
def db_session(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db_session):
    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def listing(db_session):
    donor = User(email="donor@example.com", name="donor", role=UserRole.DONOR,
                 password_hash="x", created_at=datetime.utcnow())
    db_session.add(donor)
    db_session.commit()
    start = datetime.utcnow().replace(microsecond=0)
    row = FoodResource(
        donor_id=donor.id, title="Fresh apples", category=FoodCategory("produce"), qty=1,
        unit="box", perishability=PerishabilityLevel("low"), address="1 Main St",
        coords_lat=37.0, coords_lng=-122.0, status="available", created_at=start,
        pickup_window_start=start, pickup_window_end=start + timedelta(hours=2),
        expiration_date=BEST_BY,
    )
    db_session.add(row)
    db_session.commit()
    return row


def test_utc_iso():
    assert utc_iso(None) is None
    assert utc_iso(datetime(2026, 12, 10, 19, 42, 47)) == "2026-12-10T19:42:47Z"
    pacific = timezone(timedelta(hours=-8))
    assert utc_iso(datetime(2026, 12, 10, 11, 42, 47, tzinfo=pacific)) == "2026-12-10T19:42:47Z"


def test_listing_api_marks_pickup_times_utc(client, listing):
    res = client.get("/api/listings/get")
    assert res.status_code == 200, res.text
    body = res.json()
    rows = body if isinstance(body, list) else body.get("listings", [])
    row = next(r for r in rows if r["id"] == listing.id)

    end = datetime.fromisoformat(row["pickup_window_end"].replace("Z", "+00:00"))
    start = datetime.fromisoformat(row["pickup_window_start"].replace("Z", "+00:00"))
    assert row["pickup_window_end"].endswith("Z")
    assert row["created_at"].endswith("Z")
    assert end - start == timedelta(hours=2)
    assert end.replace(tzinfo=None) == listing.pickup_window_end
    # The best-by date keeps its calendar-day form.
    assert row["expiration_date"] == "2030-12-15T00:00:00"


def test_nouri_search_marks_pickup_by_utc(listing, db_session, session_factory):
    from backend.ai.tools import _search_food_near_user

    recipient = User(email="recipient@example.com", name="recipient", role=UserRole.RECIPIENT,
                     password_hash="x", created_at=datetime.utcnow())
    db_session.add(recipient)
    db_session.commit()
    with patch("backend.app.SessionLocal", session_factory):
        result = asyncio.run(_search_food_near_user(user_id=str(recipient.id)))
    row = next(r for r in result["listings"] if r["title"] == "Fresh apples")
    assert row["pickup_by"] == utc_iso(listing.pickup_window_end)
    assert row["pickup_by"].endswith("Z")
    assert row["expiry_date"] == "2030-12-15T00:00:00"
