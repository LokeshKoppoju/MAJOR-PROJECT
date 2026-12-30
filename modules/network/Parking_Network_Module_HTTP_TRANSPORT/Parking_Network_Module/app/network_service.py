from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .config import settings
from .models import FacilityClosure, OperatingHour, SearchContext, SearchContextItem
from .security import ensure_aware_utc


class InvalidCursorError(ValueError):
    pass


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    earth_radius_m = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return int(round(earth_radius_m * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))))


def is_closed_during(
    db: Session, parking_id: str, starts_at: datetime, ends_at: datetime
) -> bool:
    starts_utc = ensure_aware_utc(starts_at)
    ends_utc = ensure_aware_utc(ends_at)
    closures = db.scalars(
        select(FacilityClosure).where(
            FacilityClosure.parking_id == parking_id,
            FacilityClosure.starts_at < ends_utc,
            FacilityClosure.ends_at > starts_utc,
        )
    ).all()
    return bool(closures)


def operating_hours_cover(
    db: Session,
    parking_id: str,
    facility_timezone: str,
    starts_at: datetime,
    ends_at: datetime,
) -> bool:
    """Return true only if the entire half-open requested interval is covered by schedule windows."""
    zone = ZoneInfo(facility_timezone)
    start_utc = ensure_aware_utc(starts_at)
    end_utc = ensure_aware_utc(ends_at)
    local_start = start_utc.astimezone(zone)
    local_end = end_utc.astimezone(zone)
    start_day = local_start.date() - timedelta(days=1)
    end_day = local_end.date()
    rows = db.scalars(select(OperatingHour).where(OperatingHour.parking_id == parking_id)).all()
    by_day: dict[int, list[OperatingHour]] = {}
    for row in rows:
        by_day.setdefault(row.day_of_week, []).append(row)

    windows: list[tuple[datetime, datetime]] = []
    day = start_day
    while day <= end_day:
        for row in by_day.get(day.weekday(), []):
            if row.is_closed or row.opens_at is None or row.closes_at is None:
                continue
            open_dt = datetime.combine(day, row.opens_at, tzinfo=zone)
            close_day = day + timedelta(days=1) if row.closes_at <= row.opens_at else day
            close_dt = datetime.combine(close_day, row.closes_at, tzinfo=zone)
            # Honor future-dated schedule rows when supplied.
            if row.valid_from and start_utc < ensure_aware_utc(row.valid_from):
                continue
            if row.valid_until and end_utc > ensure_aware_utc(row.valid_until):
                continue
            windows.append((open_dt.astimezone(timezone.utc), close_dt.astimezone(timezone.utc)))
        day += timedelta(days=1)

    windows.sort(key=lambda pair: pair[0])
    cursor = start_utc
    for window_start, window_end in windows:
        if window_end <= cursor:
            continue
        if window_start > cursor:
            return False
        cursor = max(cursor, window_end)
        if cursor >= end_utc:
            return True
    return False


def create_cursor(search_id: str, offset: int, expires_at: datetime, signing_key: str | None = None) -> str:
    payload = {
        "search_id": search_id,
        "offset": offset,
        "exp": int(ensure_aware_utc(expires_at).timestamp()),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    key = signing_key or settings.cursor_signing_key
    signature = hmac.new(key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def parse_cursor(cursor: str, expected_search_id: str, signing_key: str | None = None) -> tuple[int, int]:
    try:
        encoded, supplied_sig = cursor.rsplit(".", 1)
        key = signing_key or settings.cursor_signing_key
        expected_sig = hmac.new(
            key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, supplied_sig):
            raise InvalidCursorError("Invalid cursor signature")
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(raw.decode("utf-8"))
        if payload.get("search_id") != expected_search_id:
            raise InvalidCursorError("Cursor does not belong to this search")
        offset = payload.get("offset")
        exp = payload.get("exp")
        if not isinstance(offset, int) or offset < 0 or not isinstance(exp, int):
            raise InvalidCursorError("Malformed cursor")
        if int(datetime.now(timezone.utc).timestamp()) > exp:
            raise InvalidCursorError("Cursor expired")
        return offset, exp
    except InvalidCursorError:
        raise
    except Exception as exc:
        raise InvalidCursorError("Malformed cursor") from exc


def purge_expired_search_contexts(db: Session) -> int:
    now = datetime.now(timezone.utc)
    expired_ids = list(db.scalars(select(SearchContext.search_id).where(SearchContext.expires_at < now)).all())
    if not expired_ids:
        return 0
    db.execute(delete(SearchContextItem).where(SearchContextItem.search_id.in_(expired_ids)))
    db.execute(delete(SearchContext).where(SearchContext.search_id.in_(expired_ids)))
    db.flush()
    return len(expired_ids)


def create_search_context(
    db: Session,
    *,
    search_id: str,
    parameters: dict[str, Any],
    preferred_radius_km: float,
    effective_radius_km: float,
    radius_mode: str,
    page_size: int,
    result_items: list[dict[str, Any]],
    ttl_seconds: int | None = None,
) -> tuple[SearchContext, datetime]:
    created_at = datetime.now(timezone.utc)
    effective_ttl = settings.search_context_ttl_seconds if ttl_seconds is None else ttl_seconds
    if effective_ttl < 1:
        raise ValueError("Search context TTL must be positive")
    expires_at = created_at + timedelta(seconds=effective_ttl)
    context = SearchContext(
        search_id=search_id,
        parameters=parameters,
        preferred_radius_km=preferred_radius_km,
        effective_radius_km=effective_radius_km,
        radius_mode=radius_mode,
        page_size=page_size,
        created_at=created_at,
        expires_at=expires_at,
    )
    db.add(context)
    for index, item in enumerate(result_items):
        db.add(
            SearchContextItem(
                search_id=search_id,
                parking_id=item["parking_id"],
                sort_order=index,
                distance_meters=item["distance_meters"],
                outside_preferred_radius=item["outside_preferred_radius"],
            )
        )
    db.flush()
    return context, expires_at
