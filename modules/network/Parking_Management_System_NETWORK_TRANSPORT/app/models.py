from __future__ import annotations

import uuid
from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base
from .money import INR, event, mirror


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def uuid_str() -> str:
    return str(uuid.uuid4())


class Facility(Base):
    __tablename__ = "facility"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN")
    operating_hours: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    _legacy_base_price_per_hour: Mapped[float] = mapped_column("base_price_per_hour", Float, nullable=False, default=40.0)
    base_price_per_hour: Mapped[float] = mapped_column("base_price_per_hour_paisa", INR(), nullable=False, default=40.0)
    buffer_minutes_le_30: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    buffer_minutes_31_to_60: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    buffer_minutes_over_60: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (CheckConstraint("status IN ('OPEN','CLOSED','MAINTENANCE')", name="ck_facility_status"),)


class NetworkRequestNonce(Base):
    __tablename__ = "network_request_nonces"

    request_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    credential_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class GatewayServiceTokenUse(Base):
    """Durable one-use JTI ledger for short-lived gateway-to-PMS credentials."""
    __tablename__ = "gateway_service_token_uses"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class ParkingSlot(Base):
    __tablename__ = "parking_slots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slot_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    floor: Mapped[str] = mapped_column(String(40), nullable=False, default="G")
    zone: Mapped[str] = mapped_column(String(40), nullable=False, default="A")
    vehicle_type: Mapped[str] = mapped_column(String(24), nullable=False, default="CAR", index=True)
    operational_status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE", index=True)
    features: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    _legacy_price_per_hour: Mapped[float | None] = mapped_column("price_per_hour", Float, nullable=True)
    price_per_hour: Mapped[float | None] = mapped_column("price_per_hour_paisa", INR(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    specification: Mapped["SlotSpecification | None"] = relationship(uselist=False, cascade="all, delete-orphan")
    reservations: Mapped[list["Reservation"]] = relationship(back_populates="slot", foreign_keys="Reservation.slot_id")
    __table_args__ = (
        CheckConstraint("operational_status IN ('ACTIVE','INACTIVE','MAINTENANCE')", name="ck_slot_operational_status"),
        Index("ix_slots_type_status", "vehicle_type", "operational_status"),
    )


class Vehicle(Base):
    __tablename__ = "vehicles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    user_ref: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    plate_number: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    vehicle_type: Mapped[str] = mapped_column(String(24), nullable=False, default="CAR")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("user_ref", "plate_number", name="uq_vehicle_owner_plate"),
        UniqueConstraint("plate_number", name="uq_vehicle_plate_one_owner_per_facility"),
    )


class Reservation(Base):
    __tablename__ = "reservations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    reservation_code: Mapped[str] = mapped_column(String(24), nullable=False, unique=True, index=True)
    user_ref: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    vehicle_id: Mapped[str] = mapped_column(ForeignKey("vehicles.id"), nullable=False)
    slot_id: Mapped[int] = mapped_column(ForeignKey("parking_slots.id"), nullable=False, index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    entry_deadline: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="HELD", index=True)
    hold_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    qr_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    _legacy_scheduled_amount: Mapped[float] = mapped_column("scheduled_amount", Float, nullable=False, default=0.0)
    scheduled_amount: Mapped[float] = mapped_column("scheduled_amount_paisa", INR(), nullable=False, default=0.0)
    _legacy_price_per_hour_snapshot: Mapped[float] = mapped_column("price_per_hour_snapshot", Float, nullable=False, default=40.0)
    price_per_hour_snapshot: Mapped[float] = mapped_column("price_per_hour_snapshot_paisa", INR(), nullable=False, default=40.0)
    buffer_minutes_snapshot: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    _legacy_amount_paid: Mapped[float] = mapped_column("amount_paid", Float, nullable=False, default=0.0)
    amount_paid: Mapped[float] = mapped_column("amount_paid_paisa", INR(), nullable=False, default=0.0)
    _legacy_final_amount: Mapped[float | None] = mapped_column("final_amount", Float, nullable=True)
    final_amount: Mapped[float | None] = mapped_column("final_amount_paisa", INR(), nullable=True)
    payment_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    vehicle: Mapped[Vehicle] = relationship()
    slot: Mapped[ParkingSlot] = relationship(back_populates="reservations", foreign_keys=[slot_id])
    session: Mapped["ParkingSession | None"] = relationship(back_populates="reservation", uselist=False)
    payments: Mapped[list["Payment"]] = relationship(back_populates="reservation")
    assignments: Mapped[list["AssignmentHistory"]] = relationship(back_populates="reservation")
    notifications: Mapped[list["Notification"]] = relationship(back_populates="reservation")

    __table_args__ = (
        CheckConstraint("end_at > start_at", name="ck_reservation_interval"),
        CheckConstraint("status IN ('HELD','CONFIRMED','EXPIRED','NO_SHOW','COMPLETED','REASSIGNMENT_PENDING','CANCELLED')", name="ck_reservation_status"),
        Index("ix_reservation_interval_status", "slot_id", "status", "start_at", "end_at"),
    )


class ParkingSession(Base):
    __tablename__ = "parking_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.id"), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ENTRY_PENDING", index=True)
    entry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    actual_duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    _legacy_calculated_fee: Mapped[float | None] = mapped_column("calculated_fee", Float, nullable=True)
    calculated_fee: Mapped[float | None] = mapped_column("calculated_fee_paisa", INR(), nullable=True)
    final_payment_status: Mapped[str] = mapped_column(String(24), nullable=False, default="NOT_DUE")
    entry_gate_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    exit_gate_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    reservation: Mapped[Reservation] = relationship(back_populates="session")
    __table_args__ = (CheckConstraint("status IN ('ENTRY_PENDING','ACTIVE','OVERSTAY','EXIT_PENDING','CLOSED')", name="ck_session_status"),)


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.id"), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False, default="BOOKING")
    _legacy_amount: Mapped[float] = mapped_column("amount", Float, nullable=False)
    amount: Mapped[float] = mapped_column("amount_paisa", INR(), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    provider_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    reservation: Mapped[Reservation] = relationship(back_populates="payments")
    __table_args__ = (CheckConstraint("status IN ('PENDING','SUCCEEDED','FAILED')", name="ck_payment_status"),)


class PaymentLink(Base):
    """Durable mapping between a ParkFlow payment attempt and a provider link."""
    __tablename__ = "payment_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), nullable=False, unique=True, index=True)
    provider_link_id: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    reference_id: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    checkout_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    provider_status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    provider_payment_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class PaymentWebhookEvent(Base):
    __tablename__ = "payment_webhook_events"
    provider_event_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payment_link_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class AssignmentHistory(Base):
    __tablename__ = "reservation_assignment_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.id"), nullable=False, index=True)
    from_slot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    to_slot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    reservation: Mapped[Reservation] = relationship(back_populates="assignments")


class GateDevice(Base):
    __tablename__ = "gate_devices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    gate_id: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)
    direction: Mapped[str] = mapped_column(String(12), nullable=False)
    credential_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (CheckConstraint("direction IN ('ENTRY','EXIT','BOTH')", name="ck_gate_device_direction"),)


class GateCommand(Base):
    __tablename__ = "gate_commands"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    gate_id: Mapped[str] = mapped_column(String(80), nullable=False)
    direction: Mapped[str] = mapped_column(String(12), nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("direction IN ('ENTRY','EXIT')", name="ck_gate_direction"),
        CheckConstraint("status IN ('QUEUED','ACKNOWLEDGED','FAILED')", name="ck_gate_command_status"),
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_ref: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    reservation_id: Mapped[str | None] = mapped_column(ForeignKey("reservations.id"), nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reservation: Mapped[Reservation | None] = relationship(back_populates="notifications")


class NotificationDeliveryKey(Base):
    """Unique transaction key for generated time-window notifications."""

    __tablename__ = "notification_delivery_keys"
    key: Mapped[str] = mapped_column(String(180), primary_key=True)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.id", ondelete="CASCADE"),
                                               nullable=False, index=True)


class OperationalAlert(Base):
    __tablename__ = "operational_alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (CheckConstraint("status IN ('OPEN','RESOLVED')", name="ck_alert_status"),)

for _money_class in (Facility,ParkingSlot,Reservation,ParkingSession,Payment):
    for _operation in ("before_insert","before_update"):
        event.listen(_money_class,_operation,mirror)


class SlotSpecification(Base):
    """Additive operator-entered measurements; legacy slots remain unmeasured."""
    __tablename__ = "parking_slot_specifications"
    slot_id: Mapped[int] = mapped_column(ForeignKey("parking_slots.id"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)

class FacilityStructure(Base):
    __tablename__ = "facility_structure"
    kind: Mapped[str] = mapped_column(String(8),primary_key=True)
    floor_code: Mapped[str] = mapped_column(String(40),primary_key=True)
    code: Mapped[str] = mapped_column(String(40),primary_key=True)
    label: Mapped[str] = mapped_column(String(100),nullable=False)
    elevation_m: Mapped[float | None] = mapped_column(Float,nullable=True)
