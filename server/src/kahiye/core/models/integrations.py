import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, TenantFk, UpdatedAt, one_of


class Integration(Base):
    __tablename__ = "integrations"
    __table_args__ = (
        one_of("kind", "lookup", "webhook"),
        CheckConstraint("cardinality(signing_secret_ids) <= 2", name="signing_secret_ids"),
        CheckConstraint("timeout_ms > 0 AND timeout_ms <= 10000", name="timeout_ms"),
        UniqueConstraint("tenant_id", "id"),
        Index("integrations_one_lookup", "tenant_id", unique=True, postgresql_where=text("kind = 'lookup'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    kind: Mapped[str]
    url: Mapped[str]
    auth: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("""'{"type": "none"}'::jsonb"""))
    signing_secret_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID), server_default=text("'{}'::uuid[]"))
    timeout_ms: Mapped[int] = mapped_column(server_default=text("10000"))
    events: Mapped[list[str]] = mapped_column(server_default=text("'{}'::text[]"))
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    conformance_passed_at: Mapped[datetime | None]
    last_auth_alert_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("event_id ~ '^evt_[0-9a-f]{20}$'", name="event_id"),
        one_of("queue", "webhooks", "urgent"),
        one_of("status", "pending", "delivering", "delivered", "failed"),
        Index("webhook_deliveries_status_next_attempt_at_idx", "status", "next_attempt_at"),
        ForeignKeyConstraint(["tenant_id", "integration_id"], ["app.integrations.tenant_id", "app.integrations.id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[TenantFk]
    event_id: Mapped[str]
    integration_id: Mapped[uuid.UUID]
    event_type: Mapped[str]
    payload_ref: Mapped[dict[str, Any]] = mapped_column(JSONB)
    queue: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    attempt: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_status_code: Mapped[int | None]
    last_error: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
