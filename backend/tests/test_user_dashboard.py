"""Dashboards show the account's own numbers.

The page used to ship sample figures, so a brand-new recipient saw a "Fresh
Bread" claim, 8 completed and 24 meals, and every donor had 5 badges.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

import jwt  # noqa: E402

from backend import account_stats  # noqa: E402
from backend import app as app_module  # noqa: E402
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

PAST = timedelta(days=-2)
FUTURE = timedelta(days=2)


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db):
    def _override_get_db():
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _user(db, name, role):
    user = User(email=f"{name}@example.com", name=name, role=role, password_hash="x",
                created_at=datetime.utcnow())
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def donor(db):
    return _user(db, "donor", UserRole.DONOR)


@pytest.fixture()
def recipient(db):
    return _user(db, "recipient", UserRole.RECIPIENT)


def _listing(db, donor, status="available", ends=FUTURE, recipient=None, qty=10, unit="lbs", **extra):
    now = datetime.utcnow()
    row = FoodResource(
        donor_id=donor.id, recipient_id=recipient.id if recipient else None, title="Apples",
        category=FoodCategory("produce"), qty=qty, unit=unit, perishability=PerishabilityLevel("low"),
        address="1 Main St", status=status, claimed_at=now if recipient else None,
        pickup_window_end=now + ends, **{"created_at": now, **extra},
    )
    db.add(row)
    db.commit()
    return row


def _headers(user):
    token = jwt.encode({"sub": str(user.id), "role": user.role.value}, app_module.JWT_SECRET,
                       algorithm=app_module.JWT_ALGORITHM)
    return {"Authorization": f"Bearer {token}"}


def _dashboard(client, user):
    res = client.get("/api/user/dashboard", headers=_headers(user))
    assert res.status_code == 200, res.text
    return res.json()


def test_new_account_starts_at_zero(client, donor, recipient):
    data = _dashboard(client, recipient)
    assert data["recipient"] == {
        "active_claims": 0, "completed_claims": 0, "meals_received": 0, "total_claims": 0, "claims": [],
    }
    data = _dashboard(client, donor)
    assert data["donor"] == {
        "active_listings": 0, "total_claims": 0, "meals_shared": 0, "total_listings": 0, "listings": [],
    }


def test_recipient_claims_split_by_pickup_time(client, db, donor, recipient):
    _listing(db, donor, "pending_confirmation", FUTURE, recipient)
    _listing(db, donor, "claimed", FUTURE, recipient)
    _listing(db, donor, "claimed", PAST, recipient, qty=4)
    _listing(db, donor, "completed", FUTURE, recipient, qty=6)
    _listing(db, donor, "claimed", FUTURE, _user(db, "other", UserRole.RECIPIENT))

    mine = _dashboard(client, recipient)["recipient"]
    assert (mine["active_claims"], mine["completed_claims"], mine["total_claims"]) == (2, 2, 4)
    assert mine["meals_received"] == 35  # only the 10 lbs already picked up
    assert sorted(c["claim_status"] for c in mine["claims"]) == [
        "active", "completed", "completed", "pending_confirmation",
    ]


def test_donor_counts_only_live_listings_and_confirmed_claims(client, db, donor, recipient):
    _listing(db, donor, "available", FUTURE)
    _listing(db, donor, "available", PAST)
    _listing(db, donor, "pending", FUTURE)
    _listing(db, donor, "claimed", PAST, recipient)
    _listing(db, _user(db, "other", UserRole.DONOR), "available", FUTURE)

    mine = _dashboard(client, donor)["donor"]
    assert (mine["active_listings"], mine["total_claims"], mine["meals_shared"]) == (1, 1, 35)
    assert mine["total_listings"] == 4
    assert sorted(row["status"] for row in mine["listings"]) == ["available", "claimed", "expired", "pending"]


def test_dashboard_needs_a_valid_session(client):
    assert client.get("/api/user/dashboard").status_code in (401, 403)
    bad = client.get("/api/user/dashboard", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401


def test_new_donor_has_no_impact_or_badges(client, donor):
    res = client.get("/api/donor/impact", headers=_headers(donor))
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body["stats"].values()) == {0}
    assert body["badges"] == [] and body["recent_donations"] == []
    assert not {"co2_saved", "water_saved", "money_saved_recipients"} & set(body["stats"])


def test_impact_counts_completed_pickups_and_keeps_badges_across_timeframes(client, db, donor, recipient):
    old = datetime.utcnow() - timedelta(days=60)
    _listing(db, donor, "claimed", PAST, recipient, qty=20, created_at=old)
    _listing(db, donor, "completed", PAST, recipient, qty=20, created_at=old)

    everything = client.get("/api/donor/impact", headers=_headers(donor)).json()
    assert everything["stats"]["total_pounds"] == 40
    assert everything["stats"]["meals_provided"] == 140
    assert everything["badges"] == ["first_donation", "hundred_meals"]

    week = client.get("/api/donor/impact?timeframe=week", headers=_headers(donor)).json()
    assert week["stats"]["total_donations"] == 0 and week["recent_donations"] == []
    assert week["badges"] == everything["badges"]


def test_streak_counts_consecutive_days_not_donations():
    tz = ZoneInfo("America/Los_Angeles")
    now = datetime.utcnow()
    assert account_stats.donation_streaks([], tz) == (0, 0)
    assert account_stats.donation_streaks([now, now, now], tz) == (1, 1)
    assert account_stats.donation_streaks([now - timedelta(days=d) for d in range(3)], tz) == (3, 3)
    assert account_stats.donation_streaks([now - timedelta(days=d) for d in range(10, 18)], tz) == (0, 8)


def test_recommendations_skip_food_past_its_pickup_time(client, db, donor, recipient):
    live = _listing(db, donor, "available", FUTURE)
    _listing(db, donor, "available", PAST)
    res = client.get("/api/listings/recommended", headers=_headers(recipient))
    assert res.status_code == 200, res.text
    assert [row["id"] for row in res.json()["listings"]] == [live.id]


def test_recommendations_do_not_expose_the_donor_account(client, db, donor, recipient):
    _listing(db, donor, "available", FUTURE)
    db.expire_all()
    res = client.get("/api/listings/recommended", headers=_headers(recipient))
    assert res.json()["listings"][0]["donor"] == {"id": donor.id}
    assert "password_hash" not in res.text and donor.email not in res.text


def test_nouri_summary_matches_the_dashboard(db, session_factory, donor, recipient):
    from backend.ai import tools

    _listing(db, donor, "claimed", PAST, recipient)
    _listing(db, donor, "claimed", FUTURE, recipient)
    with patch("backend.app.SessionLocal", session_factory):
        summary = asyncio.run(tools._get_user_dashboard(str(recipient.id)))
    assert (summary["active_claims"], summary["claims_count"]) == (1, 2)
