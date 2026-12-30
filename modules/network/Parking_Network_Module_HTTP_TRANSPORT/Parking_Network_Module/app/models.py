from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Operator(Base):
    __tablename__ = "operators"

    operator_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class OperatorCredential(Base):
    __tablename__ = "operator_credentials"

    credential_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    operator_id: Mapped[str] = mapped_column(ForeignKey("operators.operator_id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Facility(Base):
    __tablename__ = "facilities"
    __table_args__ = (
        CheckConstraint("latitude >= -90 AND latitude <= 90", name="ck_facility_latitude"),
        CheckConstraint("longitude >= -180 AND longitude <= 180", name="ck_facility_longitude"),
        UniqueConstraint("operator_id", "normalized_name", "latitude", "longitude", "api_base_url", "pms_facility_ref", name="uq_facility_strong_identity"),
    )

    parking_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    operator_id: Mapped[str] = mapped_column(ForeignKey("operators.operator_id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    timezone: Mapped[str] = mapped_column(String(80), nullable=False)
    api_base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    pms_facility_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    api_version: Mapped[str] = mapped_column(String(30), nullable=False, default="v1")
    registration_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING", index=True)
    health_status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN", index=True)
    duplicate_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_health_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class VehicleType(Base):
    __tablename__ = "vehicle_types"

    vehicle_type_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class FacilityVehicleType(Base):
    __tablename__ = "facility_vehicle_types"

    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), primary_key=True)
    vehicle_type_id: Mapped[str] = mapped_column(ForeignKey("vehicle_types.vehicle_type_id", ondelete="RESTRICT"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Feature(Base):
    __tablename__ = "features"

    feature_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class FacilityFeature(Base):
    __tablename__ = "facility_features"

    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), primary_key=True)
    feature_id: Mapped[str] = mapped_column(ForeignKey("features.feature_id", ondelete="RESTRICT"), primary_key=True)
    support_status: Mapped[str] = mapped_column(String(20), nullable=False, default="SUPPORTED")
    operational_status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    operational_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class OperatingHour(Base):
    __tablename__ = "operating_hours"
    __table_args__ = (
        CheckConstraint("day_of_week >= 0 AND day_of_week <= 6", name="ck_hours_day_of_week"),
    )

    schedule_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), nullable=False, index=True)
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # Monday=0
    opens_at: Mapped[object | None] = mapped_column(Time, nullable=True)
    closes_at: Mapped[object | None] = mapped_column(Time, nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    valid_from: Mapped[object | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[object | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class FacilityCredential(Base):
    __tablename__ = "facility_credentials"

    credential_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), nullable=False, index=True)
    credential_reference: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HealthRecord(Base):
    __tablename__ = "health_records"

    health_record_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    response_time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    failure_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    sequence_no: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True, default=lambda: str(uuid4()))
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    actor_type: Mapped[str] = mapped_column(String(30), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    parking_id: Mapped[str | None] = mapped_column(ForeignKey("facilities.parking_id", ondelete="SET NULL"), nullable=True, index=True)
    request_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    result: Mapped[str] = mapped_column(String(30), nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    previous_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)


class FacilityClosure(Base):
    __tablename__ = "facility_closures"

    closure_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), nullable=False, index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SearchContext(Base):
    __tablename__ = "search_contexts"

    search_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    parameters: Mapped[dict] = mapped_column(JSON, nullable=False)
    preferred_radius_km: Mapped[float] = mapped_column(Float, nullable=False)
    effective_radius_km: Mapped[float] = mapped_column(Float, nullable=False)
    radius_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    page_size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class SearchContextItem(Base):
    __tablename__ = "search_context_items"
    __table_args__ = (UniqueConstraint("search_id", "sort_order", name="uq_search_item_order"),)

    item_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    search_id: Mapped[str] = mapped_column(ForeignKey("search_contexts.search_id", ondelete="CASCADE"), nullable=False, index=True)
    parking_id: Mapped[str] = mapped_column(ForeignKey("facilities.parking_id", ondelete="CASCADE"), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    distance_meters: Mapped[int] = mapped_column(Integer, nullable=False)
    outside_preferred_radius: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
