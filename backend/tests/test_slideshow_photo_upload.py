"""POST /api/pages/landing/slideshow-photo stores admin-uploaded slide photos.

The landing page's slideshow editor uploads photos here instead of asking
admins for a hosted image URL (Google Drive share links are pages, not
images, so they never rendered).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ALLOW_SQLITE", "1")

from backend import app as app_module  # noqa: E402
from backend.app import JWT_ALGORITHM, JWT_SECRET, app  # noqa: E402
from backend.db import get_db  # noqa: E402
from backend.models import Base, User, UserRole  # noqa: E402

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
URL = "/api/pages/landing/slideshow-photo"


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
def client(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "SLIDESHOW_UPLOAD_DIR", str(tmp_path / "slideshow"))

    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _user(db_session, email, role, is_admin):
    user = User(email=email, name=email.split("@")[0], role=role, is_admin=is_admin,
                password_hash="x", created_at=datetime.utcnow())
    db_session.add(user)
    db_session.commit()
    return user


def _headers(user):
    now = datetime.utcnow()
    token = jwt.encode(
        {"sub": str(user.id), "role": user.role.value, "iat": now, "exp": now + timedelta(hours=1)},
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return {"Authorization": f"Bearer {token}"}


def _upload(client, user, data=JPEG_BYTES, content_type="image/jpeg"):
    return client.post(URL, headers=_headers(user),
                       files={"image": ("slide.jpg", data, content_type)})


def test_admin_in_donor_role_can_upload(client, db_session, tmp_path):
    admin = _user(db_session, "admin@example.com", UserRole.DONOR, True)

    res = _upload(client, admin)

    assert res.status_code == 200, res.text
    url = res.json()["url"]
    assert url.startswith("/uploads/slideshow/") and url.endswith(".jpg")
    stored = tmp_path / "slideshow" / url.rsplit("/", 1)[1]
    assert stored.read_bytes() == JPEG_BYTES


def test_same_photo_reuses_the_file(client, db_session, tmp_path):
    admin = _user(db_session, "admin@example.com", UserRole.ADMIN, True)

    first = _upload(client, admin).json()["url"]
    second = _upload(client, admin).json()["url"]

    assert first == second
    assert len(list((tmp_path / "slideshow").iterdir())) == 1


def test_non_admin_is_refused(client, db_session, tmp_path):
    donor = _user(db_session, "donor@example.com", UserRole.DONOR, False)

    res = _upload(client, donor)

    assert res.status_code == 403
    assert not (tmp_path / "slideshow").exists()


def test_non_image_is_refused_even_if_labelled_jpeg(client, db_session):
    admin = _user(db_session, "admin@example.com", UserRole.ADMIN, True)

    res = _upload(client, admin, data=b"<html><script>alert(1)</script></html>")

    assert res.status_code == 400


def test_oversized_photo_is_refused(client, db_session):
    admin = _user(db_session, "admin@example.com", UserRole.ADMIN, True)
    big = JPEG_BYTES[:4] + b"\x00" * app_module.SLIDESHOW_MAX_IMAGE_BYTES

    res = _upload(client, admin, data=big)

    assert res.status_code == 413
