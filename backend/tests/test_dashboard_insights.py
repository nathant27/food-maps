"""Nouri's insight cards on the dashboard: every button has to lead somewhere."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

import backend.app as app_module  # noqa: E402
from backend.ai import routes as ai_routes  # noqa: E402
from backend.models import Base, FoodCategory, FoodResource, PerishabilityLevel, User, UserRole  # noqa: E402


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(app_module, "SessionLocal", factory)

    async def _allow(*_args, **_kwargs):
        return None

    monkeypatch.setattr(ai_routes, "_require_owner", _allow)
    yield factory
    engine.dispose()


def _user(factory, role, **fields):
    with factory() as db:
        user = User(name="Sam", email=f"{role}@example.com", password_hash="x", role=UserRole(role), **fields)
        db.add(user)
        db.commit()
        return user.id


def _insights(uid):
    client = TestClient(app_module.app)
    res = client.get(f"/api/ai/insights/{uid}", headers={"Authorization": "Bearer test"})
    assert res.status_code == 200, res.text
    return res.json()


def _card(body, title):
    return next((i for i in body["insights"] if i["title"] == title), None)


def test_profile_card_opens_the_profile_and_names_what_is_missing(session_factory):
    body = _insights(_user(session_factory, "donor"))
    card = _card(body, "Complete your profile")
    assert card["action"] == {"label": "Open profile", "href": "/profile"}
    assert card["message"] == "Add your address and phone so Nouri can help you faster."
    assert body["profileCompletion"] == 50


def test_filled_in_profile_is_complete_without_coordinates(session_factory):
    body = _insights(_user(session_factory, "donor", address="1 Main St", phone="5105550100"))
    assert body["profileCompletion"] == 100
    assert body["profileGaps"] == []
    assert _card(body, "Complete your profile") is None


def test_no_button_points_back_at_the_dashboard(session_factory):
    uid = _user(session_factory, "donor")
    with session_factory() as db:
        db.add(FoodResource(
            donor_id=uid, title="Apples", category=FoodCategory("produce"), qty=5, unit="lbs",
            perishability=PerishabilityLevel("low"), address="1 Main St", status="available",
            expiration_date=datetime.utcnow() + timedelta(hours=5, minutes=30),
        ))
        db.commit()
    body = _insights(uid)
    assert _card(body, "Listings expiring soon")["message"] == "1 within 48 hours: Apples (5h left)"
    assert all(i.get("message") for i in body["insights"])
    assert "/dashboard" not in [i.get("action", {}).get("href") for i in body["insights"]]
