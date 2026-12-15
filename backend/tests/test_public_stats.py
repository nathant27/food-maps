"""Home page impact totals come from real rows, never sample figures."""
from __future__ import annotations

import os
from datetime import date, datetime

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
    DistributionCenter,
    FoodCategory,
    FoodResource,
    ImpactEntry,
    PerishabilityLevel,
)


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def client(db):
    def _override_get_db():
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _claim(db, status, qty, recipient_id, claimed_at, title="Apples"):
    db.add(FoodResource(
        donor_id=1, recipient_id=recipient_id, title=title, category=FoodCategory("produce"), qty=qty,
        unit="lbs", perishability=PerishabilityLevel("low"), address="1 Main St", status=status,
        claimed_at=claimed_at,
    ))


def test_empty_database_reports_zeros(client):
    body = client.get("/api/public/stats").json()
    assert body["pounds_total_lbs"] == 0 and body["updated_on"] is None
    assert [body[k] for k in ("families_helped", "schools_supported", "organizations_supported")] == [0, 0, 0]


def test_totals_combine_listings_impact_log_and_school_partners(client, db):
    # 06:30 UTC on Oct 30 is still Oct 29 in California.
    _claim(db, "claimed", 100, 7, datetime(2025, 10, 30, 6, 30))
    _claim(db, "completed", 50, 8, datetime(2025, 10, 1))
    _claim(db, "available", 999, None, None)
    db.add_all([
        ImpactEntry(date=date(2025, 9, 1), organization="Trybe Inc.", food_saved_from_waste_lb=40, food_donated_lb=5),
        ImpactEntry(date=date(2025, 9, 2), organization="trybe inc. ", food_saved_from_waste_lb=10),
        ImpactEntry(date=date(2025, 9, 3), organization="Food shift"),
        ImpactEntry(date=date(2025, 9, 4), community_id=1, community_name="A school", families_helped=9),
        DistributionCenter(name="Partner school", school_partner=True, is_active=True),
        DistributionCenter(name="Hidden school", school_partner=True, is_active=True, hide_from_public=True),
        DistributionCenter(name="Closed school", school_partner=True, is_active=False),
        DistributionCenter(name="Pantry", is_active=True),
    ])
    db.commit()

    body = client.get("/api/public/stats").json()
    assert (body["pounds_donated_lbs"], body["pounds_recovered_lbs"], body["pounds_total_lbs"]) == (150, 50, 200)
    assert (body["families_helped"], body["schools_supported"], body["organizations_supported"]) == (2, 1, 2)
    assert body["updated_on"] == "2025-10-29"

    db.add(ImpactEntry(date=date(2026, 7, 2), organization="Food shift", food_saved_from_waste_lb=1))
    db.commit()
    assert client.get("/api/public/stats").json()["updated_on"] == "2026-07-02"


def test_test_listings_are_left_out_of_every_total(client, db):
    _claim(db, "claimed", 10, 7, datetime(2025, 10, 1), title="Fresh Oranges")
    _claim(db, "claimed", 20, 7, datetime(2025, 10, 2, 20), title="Taste test apples")
    _claim(db, "claimed", 12425, 8, datetime(2025, 10, 20), title="asdfasdf")
    _claim(db, "claimed", 112414, 9, datetime(2025, 10, 27), title=" ASDFasdfjlsdfjasdl;kfj ")
    db.commit()

    body = client.get("/api/public/stats").json()
    assert (body["pounds_total_lbs"], body["families_helped"], body["claimed_listings"]) == (30, 1, 2)
    assert body["updated_on"] == "2025-10-02"


def test_failure_is_an_error_not_made_up_numbers(client, db):
    ImpactEntry.__table__.drop(db.get_bind())
    res = client.get("/api/public/stats")
    assert res.status_code == 503
    assert "pounds_donated_lbs" not in res.json()
