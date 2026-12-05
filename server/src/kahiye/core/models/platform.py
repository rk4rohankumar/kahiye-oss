import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, UpdatedAt, one_of


class PlatformSettingsRow(Base):
    __tablename__ = "platform_settings"
    __table_args__ = (
        CheckConstraint("singleton", name="singleton"),
        one_of("sonnet5_live_thinking", "disabled", "adaptive_low"),
    )

    singleton: Mapped[bool] = mapped_column(primary_key=True, server_default=text("true"))
    a2p_enforce_from: Mapped[date]
    retention_floor_from: Mapped[date]
    retention_floor_days: Mapped[int]
    platform_dnc_enabled: Mapped[bool]
    media_endpoint_allowlist: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    engine_default_cap: Mapped[int]
    carrier_limits: Mapped[dict[str, Any]] = mapped_column(JSONB)
    sonnet5_live_thinking: Mapped[str]
    default_turn_profile: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rate_card: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    updated_by: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class PlatformDnc(Base):
    __tablename__ = "platform_dnc"

    phone_hmac: Mapped[bytes] = mapped_column(primary_key=True)
    reason: Mapped[str | None]
    source: Mapped[str | None]
    added_by: Mapped[str | None]
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
    created_at: Mapped[CreatedAt]


class EngineReplica(Base):
    __tablename__ = "engine_replicas"
    __table_args__ = (
        one_of("state", "starting", "ready", "draining", "stopped"),
        CheckConstraint("cap >= 0", name="cap"),
    )

    replica_id: Mapped[str] = mapped_column(primary_key=True)
    env: Mapped[str]
    host: Mapped[str]
    az: Mapped[str]
    state: Mapped[str]
    cap: Mapped[int]
    image_sha: Mapped[str]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    heartbeat_at: Mapped[datetime] = mapped_column(server_default=func.now())
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class EngineSlot(Base):
    __tablename__ = "engine_slots"
    __table_args__ = (
        one_of("direction", "inbound", "outbound", "web"),
        one_of("release_reason", "completed", "not_connected", "leak", "unclaimed", "engine_crash", "replica_restart"),
        Index("engine_slots_open_call_key", "call_id", unique=True, postgresql_where=text("released_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    replica_id: Mapped[str] = mapped_column(ForeignKey("app.engine_replicas.replica_id"))
    call_id: Mapped[uuid.UUID]
    tenant_id: Mapped[uuid.UUID]
    direction: Mapped[str]
    reserved_at: Mapped[datetime] = mapped_column(server_default=func.now())
    released_at: Mapped[datetime | None]
    release_reason: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class TurnProfileRow(Base):
    __tablename__ = "turn_profiles"
    __table_args__ = (
        one_of("status", "active", "retired"),
        CheckConstraint("config->>'name' = name AND (config->>'version')::int = version", name="config_matches_key"),
    )

    name: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(server_default="active")
    created_at: Mapped[CreatedAt]
