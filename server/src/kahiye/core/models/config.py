import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, TenantFk, UpdatedAt, UserFk, one_of

CONFIG_HASH_CHECK = "config_hash ~ '^sha256:[0-9a-f]{64}$'"


class Persona(Base):
    __tablename__ = "personas"
    __table_args__ = (
        UniqueConstraint("tenant_id", "slug"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version_id"],
            ["app.persona_versions.tenant_id", "app.persona_versions.persona_id", "app.persona_versions.id"],
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    slug: Mapped[str]
    name: Mapped[str]
    draft_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(server_default=text("1"))
    current_version_id: Mapped[uuid.UUID | None]
    archived_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class PersonaVersion(Base):
    __tablename__ = "persona_versions"
    __table_args__ = (
        CheckConstraint("version_no >= 1", name="version_no"),
        CheckConstraint(CONFIG_HASH_CHECK, name="config_hash"),
        UniqueConstraint("tenant_id", "persona_id", "version_no"),
        UniqueConstraint("tenant_id", "persona_id", "id"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "persona_id"], ["app.personas.tenant_id", "app.personas.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    persona_id: Mapped[uuid.UUID]
    version_no: Mapped[int]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    config_hash: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(server_default=func.now())
    published_by: Mapped[UserFk | None]
    created_at: Mapped[CreatedAt]


class Agent(Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "slug"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version_id"],
            ["app.agent_versions.tenant_id", "app.agent_versions.agent_id", "app.agent_versions.id"],
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    slug: Mapped[str]
    name: Mapped[str]
    draft_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(server_default=text("1"))
    current_version_id: Mapped[uuid.UUID | None]
    archived_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class AgentVersion(Base):
    __tablename__ = "agent_versions"
    __table_args__ = (
        CheckConstraint("version_no >= 1", name="version_no"),
        CheckConstraint(CONFIG_HASH_CHECK, name="config_hash"),
        UniqueConstraint("tenant_id", "agent_id", "version_no"),
        UniqueConstraint("tenant_id", "agent_id", "id"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "agent_id"], ["app.agents.tenant_id", "app.agents.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    agent_id: Mapped[uuid.UUID]
    version_no: Mapped[int]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    config_hash: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(server_default=func.now())
    published_by: Mapped[UserFk | None]
    created_at: Mapped[CreatedAt]


class AudioCacheEntry(Base):
    __tablename__ = "audio_cache_entries"
    __table_args__ = (
        one_of(
            "kind",
            "disclosure",
            "greeting",
            "tool_filler",
            "ttft_filler",
            "apology",
            "closing",
            "recording_stopped",
            "busy_line",
            "fallback_apology",
            "escalation_handoff",
            "escalation_alerted",
        ),
        one_of("format", "ulaw8k", "wav8k"),
        one_of("status", "pending", "ready", "failed"),
        UniqueConstraint(
            "tenant_id", "persona_version_id", "cache_key", "format", name="audio_cache_entries_entry_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "persona_version_id"], ["app.persona_versions.tenant_id", "app.persona_versions.id"]
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    cache_key: Mapped[str]
    kind: Mapped[str]
    locale: Mapped[str]
    persona_version_id: Mapped[uuid.UUID]
    format: Mapped[str]
    object_key: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class RoutingRuleRow(Base):
    __tablename__ = "routing_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "position", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["tenant_id", "agent_id"], ["app.agents.tenant_id", "app.agents.id"]),
        ForeignKeyConstraint(["tenant_id", "persona_id"], ["app.personas.tenant_id", "app.personas.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    position: Mapped[int]
    name: Mapped[str]
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    conditions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    agent_id: Mapped[uuid.UUID]
    persona_id: Mapped[uuid.UUID | None]
    variables: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class ContactAttribute(Base):
    __tablename__ = "contact_attributes"
    __table_args__ = (
        one_of("type", "string", "number", "boolean", "enum", "date"),
        UniqueConstraint("tenant_id", "key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    key: Mapped[str]
    type: Mapped[str]
    enum_values: Mapped[list[str] | None] = mapped_column(ARRAY(Text()))
    label: Mapped[str]
    prompt_visible: Mapped[bool] = mapped_column(server_default=text("false"))
    sensitive: Mapped[bool] = mapped_column(server_default=text("false"))
    pii: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
