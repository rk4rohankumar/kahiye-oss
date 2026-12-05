import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, TenantFk, UpdatedAt, UserFk, one_of

API_KEY_SCOPES = ("calls:write", "contacts:write", "compliance:write", "config:write", "read", "builder:test")


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        one_of("sector", "bfsi", "utilities", "logistics", "govt", "other"),
        one_of("status", "active", "suspended", "frozen"),
        one_of("telemarketer_mode", "tenant_is_tm", "platform_as_tm"),
        CheckConstraint("fallback_xml_hash ~ '^sha256:[0-9a-f]{64}$'", name="fallback_xml_hash"),
        ForeignKeyConstraint(
            ["id", "default_agent_id"],
            ["app.agents.tenant_id", "app.agents.id"],
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(unique=True)
    legal_name: Mapped[str]
    sector: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="active")
    timezone: Mapped[str]
    default_locale: Mapped[str]
    default_agent_id: Mapped[uuid.UUID]
    india_only_processing: Mapped[bool] = mapped_column(server_default=text("true"))
    dlt_pe_id: Mapped[str | None]
    dlt_tm_id: Mapped[str | None]
    telemarketer_mode: Mapped[str] = mapped_column(server_default="tenant_is_tm")
    sender_registration_ref: Mapped[str | None]
    internal: Mapped[bool] = mapped_column(server_default=text("false"))
    ruleset_version: Mapped[int] = mapped_column(server_default=text("0"))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    fallback_xml_hash: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(
            f"cardinality(scopes) > 0 AND scopes <@ ARRAY[{', '.join(f"'{s}'" for s in API_KEY_SCOPES)}]",
            name="scopes",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    prefix: Mapped[str] = mapped_column(unique=True)
    secret_hash: Mapped[bytes]
    name: Mapped[str]
    scopes: Mapped[list[str]]
    created_by: Mapped[UserFk | None]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class Secret(Base):
    __tablename__ = "secrets"
    __table_args__ = (
        one_of("purpose", "lookup", "tool", "webhook", "carrier", "signing"),
        UniqueConstraint("tenant_id", "name"),
        UniqueConstraint("tenant_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    name: Mapped[str]
    purpose: Mapped[str]
    ciphertext: Mapped[bytes]
    kms_key_id: Mapped[str]
    rotated_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        one_of("role", "owner", "admin", "editor", "analyst", "viewer"),
        Index("memberships_user_id_idx", "user_id"),
    )

    tenant_id: Mapped[TenantFk] = mapped_column(primary_key=True)
    user_id: Mapped[UserFk] = mapped_column(primary_key=True)
    role: Mapped[str]
    created_by: Mapped[UserFk | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        one_of("actor_kind", "user", "api_key", "platform_admin", "system"),
        Index("audit_log_tenant_created_idx", "tenant_id", text("created_at DESC"), text("id DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    actor_kind: Mapped[str]
    actor_id: Mapped[uuid.UUID | None]
    action: Mapped[str]
    resource_type: Mapped[str]
    resource_id: Mapped[str | None]
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)
    created_at: Mapped[CreatedAt]
