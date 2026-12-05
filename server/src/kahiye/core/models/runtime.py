import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKeyConstraint, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, TenantFk, UpdatedAt, one_of

CALL_STATUSES = (
    "queued",
    "blocked",
    "dialing",
    "dialing_unknown",
    "routing",
    "answering",
    "in_progress",
    "ended",
    "not_connected",
    "failed",
    "rejected",
)
ENDED_REASONS = (
    "goals_met",
    "callee_request",
    "wrong_number",
    "identity_denied",
    "message_taken",
    "callee_hangup",
    "silence",
    "max_duration",
    "transfer",
    "escalated",
    "opt_out",
    "human_fallback",
    "voicemail",
    "provider_error",
    "engine_crash",
    "lost",
    "carrier_error",
    "capacity",
    "tenant_suspended",
    "no_answer",
    "busy",
    "callee_rejected",
    "failed_to_initiate",
    "compliance_blocked",
    "other",
)
PIPELINE_STATUSES = ("pending", "running", "done", "skipped", "failed")
CALL_FK = (["tenant_id", "call_id"], ["app.calls.tenant_id", "app.calls.id"])


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        one_of("source", "csv", "api", "lookup", "unknown"),
        Index(
            "contacts_external_id_key",
            "tenant_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        Index("contacts_tenant_id_phone_e164_idx", "tenant_id", "phone_e164"),
        Index(
            "contacts_unknown_phone_key",
            "tenant_id",
            "phone_e164",
            unique=True,
            postgresql_where=text("source = 'unknown'"),
        ),
        UniqueConstraint("tenant_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    phone_e164: Mapped[str]
    external_id: Mapped[str | None]
    name: Mapped[str | None]
    language: Mapped[str | None]
    timezone: Mapped[str | None]
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    source: Mapped[str]
    last_called_at: Mapped[datetime | None]
    calls_count: Mapped[int] = mapped_column(server_default=text("0"))
    last_outcome: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


ACTIVE_STATUSES = ("dialing", "dialing_unknown", "answering", "in_progress")


class Call(Base):
    __tablename__ = "calls"
    __table_args__ = (
        one_of("direction", "inbound", "outbound", "web"),
        one_of("status", *CALL_STATUSES),
        one_of("requested_by_kind", "user", "api_key", "platform_admin", "system"),
        one_of("ended_reason", *ENDED_REASONS),
        one_of("recording_status", "none", "recording", "declined", "uploaded", "failed", "expired", "erased"),
        one_of("post_call_status", *PIPELINE_STATUSES),
        one_of("memory_status", *PIPELINE_STATUSES),
        one_of("webhook_status", *PIPELINE_STATUSES),
        UniqueConstraint("tenant_id", "carrier_call_id"),
        UniqueConstraint("campaign_contact_id", "attempt_no"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "phone_number_id"], ["app.phone_numbers.tenant_id", "app.phone_numbers.id"]),
        ForeignKeyConstraint(["tenant_id", "contact_id"], ["app.contacts.tenant_id", "app.contacts.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "agent_version_id"], ["app.agent_versions.tenant_id", "app.agent_versions.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "persona_version_id"], ["app.persona_versions.tenant_id", "app.persona_versions.id"]
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    direction: Mapped[str]
    status: Mapped[str]
    is_test: Mapped[bool] = mapped_column(server_default=text("false"))
    not_before: Mapped[datetime | None]
    engine_replica: Mapped[str | None]
    attempt_no: Mapped[int] = mapped_column(server_default=text("1"))
    request: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    from_e164: Mapped[str | None]
    to_e164: Mapped[str | None]
    phone_number_id: Mapped[uuid.UUID | None]
    contact_id: Mapped[uuid.UUID | None]
    campaign_id: Mapped[uuid.UUID | None]
    campaign_contact_id: Mapped[uuid.UUID | None]
    agent_version_id: Mapped[uuid.UUID | None]
    agent_draft_revision: Mapped[int | None]
    persona_version_id: Mapped[uuid.UUID | None]
    requested_by_kind: Mapped[str | None]
    requested_by_id: Mapped[uuid.UUID | None]
    carrier_call_id: Mapped[str | None]
    carrier_request_id: Mapped[str | None]
    idempotency_key: Mapped[str | None]
    idempotency_request_hash: Mapped[bytes | None]
    routing_trace: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    compliance_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    requested_at: Mapped[datetime] = mapped_column(server_default=func.now())
    placed_at: Mapped[datetime | None]
    answered_at: Mapped[datetime | None]
    media_started_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    carrier_ended_at: Mapped[datetime | None]
    billable_seconds: Mapped[int | None]
    ended_reason: Mapped[str | None]
    carrier_cause_code: Mapped[str | None]
    outcome: Mapped[str | None]
    summary: Mapped[str | None]
    fields: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    drift_flagged: Mapped[bool] = mapped_column(server_default=text("false"))
    latency: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cost_inr: Mapped[Decimal | None]
    recording_status: Mapped[str] = mapped_column(server_default="none")
    recording_key: Mapped[str | None]
    post_call_status: Mapped[str | None]
    memory_status: Mapped[str | None]
    webhook_status: Mapped[str | None]
    next_action: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class CallSnapshot(Base):
    __tablename__ = "call_snapshots"
    __table_args__ = (ForeignKeyConstraint(*CALL_FK),)

    call_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    compiled: Mapped[dict[str, Any]] = mapped_column(JSONB)
    config_hash: Mapped[str]
    plan_schema_version: Mapped[int]
    created_at: Mapped[CreatedAt]


class CallTurn(Base):
    __tablename__ = "call_turns"
    __table_args__ = (
        one_of("role", "user", "assistant"),
        one_of("source", "llm", "system", "user"),
        UniqueConstraint("tenant_id", "call_id", "seq"),
        ForeignKeyConstraint(*CALL_FK),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    call_id: Mapped[uuid.UUID]
    seq: Mapped[int]
    role: Mapped[str]
    source: Mapped[str]
    spoken_text: Mapped[str]
    interrupted: Mapped[bool] = mapped_column(server_default=text("false"))
    t_start_ms: Mapped[int | None]
    t_end_ms: Mapped[int | None]
    node: Mapped[str | None]
    language: Mapped[str | None]
    latency_ms: Mapped[int | None]
    created_at: Mapped[CreatedAt]


class CallEvent(Base):
    __tablename__ = "call_events"
    __table_args__ = (UniqueConstraint("tenant_id", "call_id", "seq"), ForeignKeyConstraint(*CALL_FK))

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    call_id: Mapped[uuid.UUID]
    seq: Mapped[int]
    type: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[CreatedAt]
