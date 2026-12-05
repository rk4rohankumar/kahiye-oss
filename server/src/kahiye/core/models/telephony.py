import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, TenantFk, UpdatedAt, one_of

PURPOSES = ("service", "transactional", "promotional", "government")
PURPOSES_CHECK = f"cardinality(purposes) > 0 AND purposes <@ ARRAY[{', '.join(f"'{p}'" for p in PURPOSES)}]"


class CarrierAccount(Base):
    __tablename__ = "carrier_accounts"
    __table_args__ = (
        one_of("provider", "plivo", "exotel"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "provider", "auth_id"),
        ForeignKeyConstraint(["tenant_id", "token_secret_id"], ["app.secrets.tenant_id", "app.secrets.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    provider: Mapped[str]
    auth_id: Mapped[str]
    token_secret_id: Mapped[uuid.UUID]
    api_base: Mapped[str]
    plivo_app_id: Mapped[str | None]
    compliance_application_id: Mapped[str | None]
    pacing_key: Mapped[str]
    last_dial_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class A2pDeclaration(Base):
    __tablename__ = "a2p_declarations"
    __table_args__ = (
        CheckConstraint(PURPOSES_CHECK, name="purposes"),
        one_of("status", "draft", "filed", "recorded", "rejected"),
        UniqueConstraint("tenant_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    oap: Mapped[str | None]
    cli_ranges: Mapped[list[str]]
    purposes: Mapped[list[str]]
    dlt_ref: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="draft")
    declared_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class PhoneNumber(Base):
    __tablename__ = "phone_numbers"
    __table_args__ = (
        one_of("series", "landline_10d", "mobile_10d", "tollfree", "140", "1600", "1601"),
        CheckConstraint(PURPOSES_CHECK, name="purposes"),
        CheckConstraint("inbound_reserve_slots >= 0", name="inbound_reserve_slots"),
        Index("phone_numbers_live_e164_key", "e164", unique=True, postgresql_where=text("released_at IS NULL")),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "carrier_account_id"], ["app.carrier_accounts.tenant_id", "app.carrier_accounts.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "a2p_declaration_id"], ["app.a2p_declarations.tenant_id", "app.a2p_declarations.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "inbound_default_agent_id"], ["app.agents.tenant_id", "app.agents.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    e164: Mapped[str]
    alias: Mapped[str | None]
    carrier_account_id: Mapped[uuid.UUID]
    series: Mapped[str]
    purposes: Mapped[list[str]]
    a2p_declaration_id: Mapped[uuid.UUID | None]
    inbound_enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    inbound_default_agent_id: Mapped[uuid.UUID | None]
    inbound_reserve_slots: Mapped[int]
    test_faults: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    test_turn_profile: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    test_only: Mapped[bool] = mapped_column(server_default=text("false"))
    paused_at: Mapped[datetime | None]
    paused_reason: Mapped[str | None]
    released_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class CallingPolicy(Base):
    __tablename__ = "calling_policies"
    __table_args__ = (one_of("purpose", *PURPOSES),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    purpose: Mapped[str]
    windows: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    holiday_calendar: Mapped[str | None]
    caps: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class DncEntry(Base):
    __tablename__ = "dnc_entries"
    __table_args__ = (
        one_of("source", "in_call_tool", "in_call_phrase", "complaint", "manual", "api"),
        UniqueConstraint("tenant_id", "phone_hmac"),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["app.calls.tenant_id", "app.calls.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    phone_hmac: Mapped[bytes]
    reason: Mapped[str | None]
    source: Mapped[str]
    call_id: Mapped[uuid.UUID | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
