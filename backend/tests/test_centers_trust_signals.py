"""/api/centers returns each center's trust signals.

The Providers page tags schools from school_partner/partner_badge, and the
trust-badge admin page seeds its editor from all four fields. When the
response left them out, every center looked badge-less there, and saving any
center from that page cleared the badges it really had.
"""
from __future__ import annotations

import os
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

from backend.app import app  # noqa: E402
from backend.db import get_db  # noqa: E402
from backend.models import Base, DistributionCenter, User, UserRole  # noqa: E402


@pytest.fixture()
def db_session():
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
def client(db_session):
    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def test_centers_include_trust_signals(client, db_session):
    owner = User(email="owner@example.com", name="owner", role=UserRole.ADMIN,
                 password_hash="x", created_at=datetime.utcnow())
    db_session.add(owner)
    db_session.commit()
    since = datetime(2026, 1, 15, 9, 30)
    db_session.add_all([
        DistributionCenter(
            id=1, owner_id=owner.id, name="Partner School", address="1 School St",
            coords_lat=37.77, coords_lng=-122.27, is_active=True, created_at=since,
            verified_by_aglf=True, school_partner=True, partner_badge="school",
            partner_since=since,
        ),
        DistributionCenter(
            id=2, owner_id=owner.id, name="Plain Pantry", address="2 Main St",
            coords_lat=37.78, coords_lng=-122.28, is_active=True, created_at=since,
        ),
    ])
    db_session.commit()

    res = client.get("/api/centers")
    assert res.status_code == 200
    by_id = {c["id"]: c for c in res.json()}

    partner = by_id[1]
    assert partner["verified_by_aglf"] is True
    assert partner["school_partner"] is True
    assert partner["partner_badge"] == "school"
    assert partner["partner_since"].startswith("2026-01-15T09:30")

    plain = by_id[2]
    assert plain["school_partner"] is False
    assert plain["verified_by_aglf"] is False
    assert plain["partner_badge"] is None
    assert plain["partner_since"] is None
