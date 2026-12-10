"""MySQL helpers for AI bulk listing routes (Do Good Food Maps platform)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any, Optional


def _is_placeholder_address(addr: str | None) -> bool:
    """True when the model passed a meta phrase instead of a real street address."""
    if not addr:
        return False
    s = str(addr).strip().lower()
    if not s:
        return False
    if s in {"profile address", "user profile address", "[user profile address]"}:
        return True
    if "[" in s and "profile" in s and "address" in s:
        return True
    if "profile address" in s and not any(ch.isdigit() for ch in s):
        return True
    return False


def apply_donor_defaults_to_listing(row: dict[str, Any], donor: dict[str, Any] | None) -> dict[str, Any]:
    """Copy donor profile + coordinates onto a listing row when missing."""
    if _is_placeholder_address(row.get("full_address") or row.get("location")):
        for key in ("location", "full_address", "latitude", "longitude"):
            row.pop(key, None)

    if not donor:
        return row

    if donor.get("community_id") and not row.get("community_id"):
        row["community_id"] = donor["community_id"]

    for src, dest in (
        ("name", "donor_name"),
        ("email", "donor_email"),
        ("phone", "donor_phone"),
        ("organization", "donor_type"),
    ):
        if donor.get(src) and not row.get(dest):
            row[dest] = donor[src]

    lat = donor.get("latitude")
    lng = donor.get("longitude")
    try:
        if lat is not None and lng is not None and row.get("latitude") is None:
            row["latitude"] = float(lat)
            row["longitude"] = float(lng)
    except (TypeError, ValueError):
        pass

    if not row.get("location") and not row.get("full_address"):
        donor_addr = str(donor.get("address") or "").strip()
        if donor_addr:
            row["location"] = donor_addr[:200]
            row["full_address"] = donor_addr[:200]

    return row


def fetch_donor_listing_defaults_mysql(user_id: str | int) -> dict[str, Any]:
    """Load donor profile fields to stamp onto new listing rows."""
    from backend.app import SessionLocal
    from backend.models import User

    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return {}

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            return {}
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "phone": user.phone,
            "address": user.address,
            "community_id": user.community_id,
            "latitude": user.coords_lat,
            "longitude": user.coords_lng,
        }
    finally:
        db.close()


def fetch_community_location_mysql(community_id: str | int | None) -> dict[str, Any] | None:
    """Return {id, name, address, latitude, longitude} for an active school/center."""
    if community_id is None or str(community_id).strip() in ("", "null", "None"):
        return None
    try:
        cid = int(community_id)
    except (TypeError, ValueError):
        return None

    from backend.app import SessionLocal
    from backend.models import DistributionCenter

    db = SessionLocal()
    try:
        center = (
            db.query(DistributionCenter)
            .filter(DistributionCenter.id == cid)
            .first()
        )
        if not center:
            return None
        return {
            "id": center.id,
            "name": str(center.name or "").strip() or None,
            "address": str(center.address or "").strip() or None,
            "latitude": center.coords_lat,
            "longitude": center.coords_lng,
        }
    finally:
        db.close()


def apply_community_location_to_listing(
    row: dict[str, Any],
    center: dict[str, Any] | None,
) -> dict[str, Any]:
    """Copy school pin/address onto a listing when it has none of its own."""
    if not center:
        return row
    if row.get("latitude") is None and center.get("latitude") is not None:
        try:
            row["latitude"] = float(center["latitude"])
            row["longitude"] = float(center["longitude"])
        except (TypeError, ValueError):
            pass
    if not str(row.get("location") or row.get("full_address") or row.get("address") or "").strip():
        addr = str(center.get("address") or "").strip()
        if addr:
            row["location"] = addr[:200]
            row["full_address"] = addr[:200]
            row["address"] = addr[:255]
    return row


def backfill_listing_coords_from_community_mysql() -> int:
    """Stamp school coordinates onto existing listings that have a community but no pin."""
    from sqlalchemy import or_

    from backend.app import SessionLocal
    from backend.models import DistributionCenter, FoodResource

    db = SessionLocal()
    updated = 0
    try:
        rows = (
            db.query(FoodResource)
            .filter(FoodResource.community_id.isnot(None))
            .filter(or_(FoodResource.coords_lat.is_(None), FoodResource.coords_lng.is_(None)))
            .all()
        )
        for item in rows:
            center = (
                db.query(DistributionCenter)
                .filter(DistributionCenter.id == item.community_id)
                .first()
            )
            if not center or center.coords_lat is None or center.coords_lng is None:
                continue
            item.coords_lat = float(center.coords_lat)
            item.coords_lng = float(center.coords_lng)
            if not str(item.address or "").strip() and center.address:
                item.address = str(center.address).strip()[:255]
            updated += 1
        if updated:
            db.commit()
        return updated
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def resolve_community_mysql(
    community_name: Optional[str] = None,
    community_id: Optional[str | int] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Resolve community name/id against MySQL DistributionCenter catalog.

    Do Good Food Maps has no separate ``communities`` table; active distribution
    centers are the chip/catalog source of truth for local MySQL.
    """
    from backend.app import SessionLocal
    from backend.models import DistributionCenter
    from backend.tools import (
        _best_community_name_match,
        _looks_like_community_id,
        _sanitize_community_query,
    )

    raw_id = str(community_id or "").strip()
    raw_name = (community_name or "").strip()

    if raw_id and not _looks_like_community_id(raw_id):
        if not raw_name:
            raw_name = raw_id
        raw_id = ""

    db = SessionLocal()
    try:
        if raw_id:
            try:
                cid_int = int(raw_id)
            except (TypeError, ValueError):
                cid_int = None
            if cid_int is not None:
                row = (
                    db.query(DistributionCenter)
                    .filter(DistributionCenter.id == cid_int)
                    .filter(DistributionCenter.is_active == True)  # noqa: E712
                    .first()
                )
                if row and str(row.name or "").strip():
                    return str(row.id), str(row.name).strip()

        name = _sanitize_community_query(raw_name)
        if not name:
            return None, None

        centers = (
            db.query(DistributionCenter)
            .filter(DistributionCenter.is_active == True)  # noqa: E712
            .all()
        )
        rows = [
            {"id": c.id, "name": str(c.name).strip()}
            for c in centers
            if str(c.name or "").strip()
        ]
        if not rows:
            return None, None

        # Exact / case-insensitive name first
        lower = name.lower()
        for row in rows:
            if str(row["name"]).lower() == lower:
                return str(row["id"]), row["name"]
        for row in rows:
            if lower in str(row["name"]).lower():
                return str(row["id"]), row["name"]

        hit = _best_community_name_match(name, rows)
        if hit:
            return str(hit["id"]), hit.get("name")
        return None, None
    finally:
        db.close()


def insert_bulk_listing_mysql(row: dict[str, Any], tz=None) -> dict[str, Any]:
    """Insert one listing row into food_resources; returns {id, status}.

    tz is the uploader's ZoneInfo (platform default when None)."""
    from backend.app import SessionLocal
    from backend.models import FoodResource, FoodCategory, PerishabilityLevel

    try:
        donor_id = int(row.get("user_id") or row.get("donor_id"))
    except (TypeError, ValueError):
        raise ValueError("invalid user_id")

    cat_raw = str(row.get("category") or "other").strip().lower()
    try:
        category = FoodCategory(cat_raw)
    except ValueError:
        category = FoodCategory.PACKAGED

    perish_map = {
        "produce": PerishabilityLevel.HIGH,
        "prepared": PerishabilityLevel.HIGH,
        "bakery": PerishabilityLevel.MEDIUM,
        "fruit": PerishabilityLevel.MEDIUM,
        "leftovers": PerishabilityLevel.HIGH,
    }
    perishability = perish_map.get(cat_raw, PerishabilityLevel.MEDIUM)

    expiry = row.get("expiry_date")
    expiration_date = None
    if expiry:
        try:
            if isinstance(expiry, str):
                expiration_date = datetime.fromisoformat(expiry[:10])
            elif isinstance(expiry, date):
                expiration_date = datetime.combine(expiry, datetime.min.time())
        except ValueError:
            expiration_date = None

    address = (
        str(row.get("location") or row.get("full_address") or row.get("address") or "").strip()[:255]
        or None
    )
    lat = row.get("latitude")
    lng = row.get("longitude")
    try:
        coords_lat = float(lat) if lat is not None else None
        coords_lng = float(lng) if lng is not None else None
    except (TypeError, ValueError):
        coords_lat = coords_lng = None

    images_json = None
    image_url = row.get("image_url")
    if image_url and str(image_url).strip():
        images_json = json.dumps([str(image_url).strip()[:1024]])

    dietary_tags = row.get("dietary_tags")
    allergens = row.get("allergens")
    if isinstance(dietary_tags, list):
        dietary_tags = json.dumps(dietary_tags)
    if isinstance(allergens, list):
        allergens = json.dumps(allergens)

    now = datetime.utcnow()
    # Pickable until the end of the best-by day on the uploader's clock.
    # expiration_date is that day at midnight; as the pickup end it read as
    # midnight UTC, the afternoon before in California.
    if expiration_date is not None:
        from backend.timefmt import end_of_local_day_utc, zone
        pickup_end = end_of_local_day_utc(expiration_date, tz or zone())
    else:
        pickup_end = now + timedelta(days=3)

    community_id = None
    raw_cid = row.get("community_id")
    if raw_cid is not None and str(raw_cid).strip() not in ("", "null", "None"):
        try:
            community_id = int(raw_cid)
        except (TypeError, ValueError):
            community_id = None

    listing_status = str(row.get("status") or "available").strip().lower()
    if listing_status not in {"available", "pending"}:
        listing_status = "available"

    db = SessionLocal()
    try:
        if community_id is not None and (coords_lat is None or coords_lng is None):
            from backend.models import DistributionCenter

            center = (
                db.query(DistributionCenter)
                .filter(DistributionCenter.id == community_id)
                .first()
            )
            if center is not None and center.coords_lat is not None and center.coords_lng is not None:
                coords_lat = float(center.coords_lat)
                coords_lng = float(center.coords_lng)
                if not address and center.address:
                    address = str(center.address).strip()[:255] or None

        item = FoodResource(
            donor_id=donor_id,
            title=str(row.get("title") or "Food donation")[:255],
            description=(str(row.get("description")).strip()[:2000] if row.get("description") else None),
            category=category,
            qty=float(row.get("quantity") or 1),
            unit=str(row.get("unit") or "items")[:255],
            perishability=perishability,
            expiration_date=expiration_date,
            pickup_window_start=now,
            pickup_window_end=pickup_end,
            address=address,
            coords_lat=coords_lat,
            coords_lng=coords_lng,
            community_id=community_id,
            status=listing_status,
            images=images_json,
            dietary_tags=dietary_tags if isinstance(dietary_tags, str) else None,
            allergens=allergens if isinstance(allergens, str) else None,
            created_at=now,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return {"id": item.id, "status": item.status}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def fetch_active_communities_mysql(
    user_id: str | int | None = None,
    max_results: int = 100,
) -> list[dict[str, Any]]:
    """Return active distribution centers as [{id, name}, ...] for chip picks."""
    from backend.app import SessionLocal
    from backend.models import DistributionCenter, User

    try:
        max_results = max(1, min(int(max_results or 100), 500))
    except (TypeError, ValueError):
        max_results = 100

    user_lat = user_lng = None
    if user_id is not None:
        try:
            uid = int(user_id)
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == uid).first()
                if user and user.coords_lat is not None and user.coords_lng is not None:
                    user_lat = float(user.coords_lat)
                    user_lng = float(user.coords_lng)
            finally:
                db.close()
        except (TypeError, ValueError):
            pass

    db = SessionLocal()
    try:
        centers = (
            db.query(DistributionCenter)
            .filter(DistributionCenter.is_active == True)  # noqa: E712
            .all()
        )
        rows: list[dict[str, Any]] = []
        for c in centers:
            name = str(c.name or "").strip()
            if not name:
                continue
            rows.append({
                "id": c.id,
                "name": name,
                "latitude": c.coords_lat,
                "longitude": c.coords_lng,
                "address": c.address,
            })
        if user_lat is not None and user_lng is not None:
            def _dist(row: dict) -> float:
                lat = row.get("latitude")
                lng = row.get("longitude")
                if lat is None or lng is None:
                    return 1e9
                try:
                    import math
                    d_lat = math.radians(float(lat) - user_lat)
                    d_lon = math.radians(float(lng) - user_lng)
                    a = (
                        math.sin(d_lat / 2) ** 2
                        + math.cos(math.radians(user_lat))
                        * math.cos(math.radians(float(lat)))
                        * math.sin(d_lon / 2) ** 2
                    )
                    return 6371.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
                except Exception:
                    return 1e9
            rows.sort(key=_dist)
        return rows[:max_results]
    finally:
        db.close()


def insert_listing_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """Shared insert helper for bulk routes and chat post tools."""
    return insert_bulk_listing_mysql(row)


def normalize_and_apply_donor(row: dict, donor: dict | None) -> dict:
    """Apply donor defaults using shared logic."""
    return apply_donor_defaults_to_listing(dict(row), donor)
