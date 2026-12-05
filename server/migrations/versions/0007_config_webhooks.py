"""integrations, webhook deliveries, calls.next_action, the fallback XML hash and the widened version guard

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import create_definer, drop_definer, enable_tenant_rls, grant_platform_resolver_read, grant_tenant_table
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERSIONED = (("personas", "persona_versions", "persona_id"), ("agents", "agent_versions", "agent_id"))
OLD_KINDS = (
    "kind IN ('disclosure', 'greeting', 'tool_filler', 'ttft_filler', 'apology', 'closing',"
    " 'recording_stopped', 'busy_line', 'fallback_apology')"
)
NEW_KINDS = OLD_KINDS.removesuffix(")") + ", 'escalation_handoff', 'escalation_alerted')"
GUARD = """
CREATE OR REPLACE FUNCTION app.forbid_mutating_published() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'published versions are immutable';
  END IF;
  RETURN NEW;
END $$
"""
OLD_GUARD = """
CREATE OR REPLACE FUNCTION app.forbid_mutating_published() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.config IS DISTINCT FROM OLD.config OR NEW.config_hash IS DISTINCT FROM OLD.config_hash THEN
    RAISE EXCEPTION 'published versions are immutable';
  END IF;
  RETURN NEW;
END $$
"""
DUE_SIGNATURE = "platform.due_webhook_deliveries(timestamptz, integer)"
DUE_WEBHOOK_DELIVERIES = """
CREATE FUNCTION platform.due_webhook_deliveries(p_now timestamptz, p_cap integer)
RETURNS TABLE (id uuid, tenant_id uuid, queue text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT d.id, d.tenant_id, d.queue FROM (
    SELECT w.id, w.tenant_id, w.queue, w.next_attempt_at, w.created_at,
           row_number() OVER (PARTITION BY w.integration_id ORDER BY w.next_attempt_at, w.created_at, w.id) AS n,
           (SELECT count(*) FROM app.webhook_deliveries f
             WHERE f.integration_id = w.integration_id AND f.status = 'delivering') AS busy
      FROM app.webhook_deliveries w
     WHERE w.status = 'pending' AND w.next_attempt_at <= p_now
  ) d
   WHERE d.n <= p_cap - d.busy
   ORDER BY d.next_attempt_at, d.created_at, d.id
$$
"""

STALE_SIGNATURE = "platform.stale_webhook_deliveries(timestamptz)"
STALE_WEBHOOK_DELIVERIES = """
CREATE FUNCTION platform.stale_webhook_deliveries(p_before timestamptz)
RETURNS TABLE (id uuid, tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT w.id, w.tenant_id FROM app.webhook_deliveries w
   WHERE w.status = 'delivering' AND w.updated_at < p_before
   ORDER BY w.updated_at, w.id
$$
"""


def upgrade() -> None:
    op.create_table(
        "integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column(
            "auth",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("""'{"type": "none"}'::jsonb"""),
            nullable=False,
        ),
        sa.Column(
            "signing_secret_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'::uuid[]"), nullable=False
        ),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("10000"), nullable=False),
        sa.Column("events", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("conformance_passed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('lookup', 'webhook')", name=op.f("integrations_kind_check")),
        sa.CheckConstraint("cardinality(signing_secret_ids) <= 2", name=op.f("integrations_signing_secret_ids_check")),
        sa.CheckConstraint("timeout_ms > 0 AND timeout_ms <= 10000", name=op.f("integrations_timeout_ms_check")),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("integrations_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("integrations_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("integrations_tenant_id_id_key")),
        schema="app",
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("payload_ref", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("queue", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("event_id ~ '^evt_[0-9a-f]{20}$'", name=op.f("webhook_deliveries_event_id_check")),
        sa.CheckConstraint("queue IN ('webhooks', 'urgent')", name=op.f("webhook_deliveries_queue_check")),
        sa.CheckConstraint(
            "status IN ('pending', 'delivering', 'delivered', 'failed')", name=op.f("webhook_deliveries_status_check")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "integration_id"],
            ["app.integrations.tenant_id", "app.integrations.id"],
            name=op.f("webhook_deliveries_tenant_id_integration_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("webhook_deliveries_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("webhook_deliveries_pkey")),
        schema="app",
    )
    op.create_index(
        "webhook_deliveries_status_next_attempt_at_idx",
        "webhook_deliveries",
        ["status", "next_attempt_at"],
        schema="app",
    )
    for table in ("integrations", "webhook_deliveries"):
        enable_tenant_rls(table)
        grant_tenant_table(table)
    grant_platform_resolver_read(
        "webhook_deliveries",
        ["id", "tenant_id", "integration_id", "queue", "status", "next_attempt_at", "created_at", "updated_at"],
    )

    op.add_column(
        "calls", sa.Column("next_action", postgresql.JSONB(astext_type=sa.Text()), nullable=True), schema="app"
    )
    op.add_column("tenants", sa.Column("fallback_xml_hash", sa.Text(), nullable=True), schema="app")
    op.create_check_constraint(
        op.f("tenants_fallback_xml_hash_check"), "tenants", "fallback_xml_hash ~ '^sha256:[0-9a-f]{64}$'", schema="app"
    )
    op.drop_constraint(op.f("audio_cache_entries_kind_check"), "audio_cache_entries", schema="app", type_="check")
    op.create_check_constraint(op.f("audio_cache_entries_kind_check"), "audio_cache_entries", NEW_KINDS, schema="app")

    for parent, versions, parent_id in VERSIONED:
        op.create_unique_constraint(
            op.f(f"{versions}_tenant_id_{parent_id}_id_key"), versions, ["tenant_id", parent_id, "id"], schema="app"
        )
        op.drop_constraint(f"{parent}_tenant_id_current_version_id_fkey", parent, schema="app", type_="foreignkey")
        op.create_foreign_key(
            f"{parent}_tenant_id_id_current_version_id_fkey",
            parent,
            versions,
            ["tenant_id", "id", "current_version_id"],
            ["tenant_id", parent_id, "id"],
            source_schema="app",
            referent_schema="app",
            deferrable=True,
            initially="DEFERRED",
        )
        op.execute(
            f"CREATE TRIGGER {versions}_forbid_deleting_published BEFORE DELETE ON app.{versions}"
            " FOR EACH ROW EXECUTE FUNCTION app.forbid_mutating_published()"
        )
    op.execute(GUARD)
    create_definer(DUE_SIGNATURE, DUE_WEBHOOK_DELIVERIES)
    create_definer(STALE_SIGNATURE, STALE_WEBHOOK_DELIVERIES)


def downgrade() -> None:
    drop_definer(STALE_SIGNATURE)
    drop_definer(DUE_SIGNATURE)
    op.execute(OLD_GUARD)
    for parent, versions, parent_id in VERSIONED:
        op.execute(f"DROP TRIGGER {versions}_forbid_deleting_published ON app.{versions}")
        op.drop_constraint(f"{parent}_tenant_id_id_current_version_id_fkey", parent, schema="app", type_="foreignkey")
        op.create_foreign_key(
            f"{parent}_tenant_id_current_version_id_fkey",
            parent,
            versions,
            ["tenant_id", "current_version_id"],
            ["tenant_id", "id"],
            source_schema="app",
            referent_schema="app",
            deferrable=True,
            initially="DEFERRED",
        )
        op.drop_constraint(op.f(f"{versions}_tenant_id_{parent_id}_id_key"), versions, schema="app", type_="unique")
    op.drop_constraint(op.f("audio_cache_entries_kind_check"), "audio_cache_entries", schema="app", type_="check")
    op.execute("ALTER TABLE app.audio_cache_entries NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM app.audio_cache_entries WHERE kind IN ('escalation_handoff', 'escalation_alerted')")
    op.execute("ALTER TABLE app.audio_cache_entries FORCE ROW LEVEL SECURITY")
    op.create_check_constraint(op.f("audio_cache_entries_kind_check"), "audio_cache_entries", OLD_KINDS, schema="app")
    op.drop_constraint(op.f("tenants_fallback_xml_hash_check"), "tenants", schema="app", type_="check")
    op.drop_column("tenants", "fallback_xml_hash", schema="app")
    op.drop_column("calls", "next_action", schema="app")
    op.drop_table("webhook_deliveries", schema="app")
    op.drop_table("integrations", schema="app")
