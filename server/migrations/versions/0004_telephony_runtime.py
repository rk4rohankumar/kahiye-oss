"""telephony, callee and runtime tables, resolve_inbound_number and engine slot reservation

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import create_definer, drop_definer, enable_tenant_rls, grant_platform_resolver_read, grant_tenant_table
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "carrier_accounts",
    "a2p_declarations",
    "phone_numbers",
    "calling_policies",
    "contacts",
    "calls",
    "call_snapshots",
    "call_turns",
    "call_events",
    "dnc_entries",
)
RESOLVE_INBOUND_NUMBER = """
CREATE FUNCTION platform.resolve_inbound_number(e164 text)
RETURNS TABLE (tenant_id uuid, phone_number_id uuid, carrier_account_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT p.tenant_id, p.id, p.carrier_account_id FROM app.phone_numbers p
   WHERE p.e164 = resolve_inbound_number.e164 AND p.released_at IS NULL
$$
"""
RESERVE_ENGINE_SLOT = """
CREATE FUNCTION platform.reserve_engine_slot(call_id uuid, tenant_id uuid, direction text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
DECLARE
  chosen text;
  total_cap bigint;
  total_used bigint;
  reserve bigint;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('engine_slots'));
  SELECT s.replica_id INTO chosen FROM app.engine_slots s
   WHERE s.call_id = reserve_engine_slot.call_id AND s.released_at IS NULL;
  IF FOUND THEN RETURN chosen; END IF;
  SELECT coalesce(sum(r.cap), 0), coalesce(sum(u.used), 0) INTO total_cap, total_used
    FROM app.engine_replicas r
    CROSS JOIN LATERAL (SELECT count(*) AS used FROM app.engine_slots s
                         WHERE s.replica_id = r.replica_id AND s.released_at IS NULL) u
   WHERE r.state = 'ready' AND r.heartbeat_at > now() - interval '15 seconds';
  SELECT least(coalesce(sum(p.inbound_reserve_slots), 0), greatest(total_cap - 1, 0)) INTO reserve
    FROM app.phone_numbers p WHERE p.inbound_enabled AND p.released_at IS NULL;
  IF total_used + 1 > total_cap - (CASE WHEN reserve_engine_slot.direction = 'inbound' THEN 0 ELSE reserve END) THEN
    RETURN NULL;
  END IF;
  SELECT r.replica_id INTO chosen
    FROM app.engine_replicas r
    CROSS JOIN LATERAL (SELECT count(*) AS used FROM app.engine_slots s
                         WHERE s.replica_id = r.replica_id AND s.released_at IS NULL) u
   WHERE r.state = 'ready' AND r.heartbeat_at > now() - interval '15 seconds' AND u.used < r.cap
   ORDER BY u.used::numeric / r.cap, u.used, r.replica_id
   LIMIT 1;
  IF chosen IS NULL THEN RETURN NULL; END IF;
  INSERT INTO app.engine_slots (replica_id, call_id, tenant_id, direction)
  VALUES (chosen, reserve_engine_slot.call_id, reserve_engine_slot.tenant_id, reserve_engine_slot.direction);
  RETURN chosen;
END $$
"""


def upgrade() -> None:
    op.create_table(
        "carrier_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("auth_id", sa.Text(), nullable=False),
        sa.Column("token_secret_id", sa.Uuid(), nullable=False),
        sa.Column("api_base", sa.Text(), nullable=False),
        sa.Column("plivo_app_id", sa.Text(), nullable=True),
        sa.Column("compliance_application_id", sa.Text(), nullable=True),
        sa.Column("pacing_key", sa.Text(), nullable=False),
        sa.Column("last_dial_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider IN ('plivo', 'exotel')", name=op.f("carrier_accounts_provider_check")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "token_secret_id"],
            ["app.secrets.tenant_id", "app.secrets.id"],
            name=op.f("carrier_accounts_tenant_id_token_secret_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("carrier_accounts_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("carrier_accounts_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("carrier_accounts_tenant_id_id_key")),
        sa.UniqueConstraint(
            "tenant_id", "provider", "auth_id", name=op.f("carrier_accounts_tenant_id_provider_auth_id_key")
        ),
        schema="app",
    )
    op.create_table(
        "a2p_declarations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("oap", sa.Text(), nullable=True),
        sa.Column("cli_ranges", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("purposes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("dlt_ref", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("declared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "cardinality(purposes) > 0 AND purposes <@ ARRAY['service', 'transactional', 'promotional', 'government']",
            name=op.f("a2p_declarations_purposes_check"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'filed', 'recorded', 'rejected')", name=op.f("a2p_declarations_status_check")
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("a2p_declarations_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("a2p_declarations_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("a2p_declarations_tenant_id_id_key")),
        schema="app",
    )
    op.create_table(
        "phone_numbers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("e164", sa.Text(), nullable=False),
        sa.Column("alias", sa.Text(), nullable=True),
        sa.Column("carrier_account_id", sa.Uuid(), nullable=False),
        sa.Column("series", sa.Text(), nullable=False),
        sa.Column("purposes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("a2p_declaration_id", sa.Uuid(), nullable=True),
        sa.Column("inbound_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("inbound_default_agent_id", sa.Uuid(), nullable=True),
        sa.Column("inbound_reserve_slots", sa.Integer(), nullable=False),
        sa.Column("test_faults", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("test_turn_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("test_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_reason", sa.Text(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "cardinality(purposes) > 0 AND purposes <@ ARRAY['service', 'transactional', 'promotional', 'government']",
            name=op.f("phone_numbers_purposes_check"),
        ),
        sa.CheckConstraint(
            "series IN ('landline_10d', 'mobile_10d', 'tollfree', '140', '1600', '1601')",
            name=op.f("phone_numbers_series_check"),
        ),
        sa.CheckConstraint("inbound_reserve_slots >= 0", name=op.f("phone_numbers_inbound_reserve_slots_check")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "a2p_declaration_id"],
            ["app.a2p_declarations.tenant_id", "app.a2p_declarations.id"],
            name=op.f("phone_numbers_tenant_id_a2p_declaration_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "carrier_account_id"],
            ["app.carrier_accounts.tenant_id", "app.carrier_accounts.id"],
            name=op.f("phone_numbers_tenant_id_carrier_account_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "inbound_default_agent_id"],
            ["app.agents.tenant_id", "app.agents.id"],
            name=op.f("phone_numbers_tenant_id_inbound_default_agent_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("phone_numbers_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("phone_numbers_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("phone_numbers_tenant_id_id_key")),
        schema="app",
    )
    op.create_index(
        "phone_numbers_live_e164_key",
        "phone_numbers",
        ["e164"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_table(
        "calling_policies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("windows", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("holiday_calendar", sa.Text(), nullable=True),
        sa.Column(
            "caps", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('service', 'transactional', 'promotional', 'government')",
            name=op.f("calling_policies_purpose_check"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("calling_policies_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("calling_policies_pkey")),
        schema="app",
    )
    op.create_table(
        "contacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("phone_e164", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("timezone", sa.Text(), nullable=True),
        sa.Column(
            "attributes", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("last_called_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("calls_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_outcome", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('csv', 'api', 'lookup', 'unknown')", name=op.f("contacts_source_check")),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("contacts_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("contacts_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("contacts_tenant_id_id_key")),
        schema="app",
    )
    op.create_index(
        "contacts_external_id_key",
        "contacts",
        ["tenant_id", "external_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )
    op.create_index(
        "contacts_tenant_id_phone_e164_idx", "contacts", ["tenant_id", "phone_e164"], unique=False, schema="app"
    )
    op.create_index(
        "contacts_unknown_phone_key",
        "contacts",
        ["tenant_id", "phone_e164"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("source = 'unknown'"),
    )
    op.create_table(
        "calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("is_test", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("engine_replica", sa.Text(), nullable=True),
        sa.Column("attempt_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("request", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("from_e164", sa.Text(), nullable=True),
        sa.Column("to_e164", sa.Text(), nullable=True),
        sa.Column("phone_number_id", sa.Uuid(), nullable=True),
        sa.Column("contact_id", sa.Uuid(), nullable=True),
        sa.Column("campaign_id", sa.Uuid(), nullable=True),
        sa.Column("campaign_contact_id", sa.Uuid(), nullable=True),
        sa.Column("agent_version_id", sa.Uuid(), nullable=True),
        sa.Column("agent_draft_revision", sa.Integer(), nullable=True),
        sa.Column("persona_version_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_kind", sa.Text(), nullable=True),
        sa.Column("requested_by_id", sa.Uuid(), nullable=True),
        sa.Column("carrier_call_id", sa.Text(), nullable=True),
        sa.Column("carrier_request_id", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column("idempotency_request_hash", sa.LargeBinary(), nullable=True),
        sa.Column("routing_trace", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("compliance_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("media_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("carrier_ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("billable_seconds", sa.Integer(), nullable=True),
        sa.Column("ended_reason", sa.Text(), nullable=True),
        sa.Column("carrier_cause_code", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("drift_flagged", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("latency", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("cost_inr", sa.Numeric(), nullable=True),
        sa.Column("recording_status", sa.Text(), server_default="none", nullable=False),
        sa.Column("recording_key", sa.Text(), nullable=True),
        sa.Column("post_call_status", sa.Text(), nullable=True),
        sa.Column("memory_status", sa.Text(), nullable=True),
        sa.Column("webhook_status", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("direction IN ('inbound', 'outbound', 'web')", name=op.f("calls_direction_check")),
        sa.CheckConstraint(
            "ended_reason IN ('goals_met', 'callee_request', 'wrong_number', 'identity_denied', 'message_taken',"
            " 'callee_hangup', 'silence', 'max_duration', 'transfer', 'escalated', 'opt_out', 'human_fallback',"
            " 'voicemail', 'provider_error', 'engine_crash', 'lost', 'carrier_error', 'capacity', 'tenant_suspended',"
            " 'no_answer', 'busy', 'callee_rejected', 'failed_to_initiate', 'compliance_blocked', 'other')",
            name=op.f("calls_ended_reason_check"),
        ),
        sa.CheckConstraint(
            "memory_status IN ('pending', 'running', 'done', 'skipped', 'failed')",
            name=op.f("calls_memory_status_check"),
        ),
        sa.CheckConstraint(
            "post_call_status IN ('pending', 'running', 'done', 'skipped', 'failed')",
            name=op.f("calls_post_call_status_check"),
        ),
        sa.CheckConstraint(
            "recording_status IN ('none', 'recording', 'declined', 'uploaded', 'failed', 'expired', 'erased')",
            name=op.f("calls_recording_status_check"),
        ),
        sa.CheckConstraint(
            "requested_by_kind IN ('user', 'api_key', 'platform_admin', 'system')",
            name=op.f("calls_requested_by_kind_check"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'blocked', 'dialing', 'dialing_unknown', 'routing', 'answering', 'in_progress',"
            " 'ended', 'not_connected', 'failed', 'rejected')",
            name=op.f("calls_status_check"),
        ),
        sa.CheckConstraint(
            "webhook_status IN ('pending', 'running', 'done', 'skipped', 'failed')",
            name=op.f("calls_webhook_status_check"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "agent_version_id"],
            ["app.agent_versions.tenant_id", "app.agent_versions.id"],
            name=op.f("calls_tenant_id_agent_version_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["app.contacts.tenant_id", "app.contacts.id"],
            name=op.f("calls_tenant_id_contact_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "persona_version_id"],
            ["app.persona_versions.tenant_id", "app.persona_versions.id"],
            name=op.f("calls_tenant_id_persona_version_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "phone_number_id"],
            ["app.phone_numbers.tenant_id", "app.phone_numbers.id"],
            name=op.f("calls_tenant_id_phone_number_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("calls_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("calls_pkey")),
        sa.UniqueConstraint("campaign_contact_id", "attempt_no", name=op.f("calls_campaign_contact_id_attempt_no_key")),
        sa.UniqueConstraint("tenant_id", "carrier_call_id", name=op.f("calls_tenant_id_carrier_call_id_key")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("calls_tenant_id_id_key")),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name=op.f("calls_tenant_id_idempotency_key_key")),
        schema="app",
    )
    op.create_table(
        "call_snapshots",
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("compiled", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("config_hash", sa.Text(), nullable=False),
        sa.Column("plan_schema_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["app.calls.tenant_id", "app.calls.id"],
            name=op.f("call_snapshots_tenant_id_call_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("call_snapshots_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("call_id", name=op.f("call_snapshots_pkey")),
        schema="app",
    )
    op.create_table(
        "call_turns",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("spoken_text", sa.Text(), nullable=False),
        sa.Column("interrupted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("t_start_ms", sa.Integer(), nullable=True),
        sa.Column("t_end_ms", sa.Integer(), nullable=True),
        sa.Column("node", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant')", name=op.f("call_turns_role_check")),
        sa.CheckConstraint("source IN ('llm', 'system', 'user')", name=op.f("call_turns_source_check")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["app.calls.tenant_id", "app.calls.id"],
            name=op.f("call_turns_tenant_id_call_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("call_turns_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("call_turns_pkey")),
        sa.UniqueConstraint("tenant_id", "call_id", "seq", name=op.f("call_turns_tenant_id_call_id_seq_key")),
        schema="app",
    )
    op.create_table(
        "call_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column(
            "payload", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["app.calls.tenant_id", "app.calls.id"],
            name=op.f("call_events_tenant_id_call_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("call_events_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("call_events_pkey")),
        sa.UniqueConstraint("tenant_id", "call_id", "seq", name=op.f("call_events_tenant_id_call_id_seq_key")),
        schema="app",
    )
    op.create_table(
        "dnc_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("phone_hmac", sa.LargeBinary(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "source IN ('in_call_tool', 'in_call_phrase', 'complaint', 'manual', 'api')",
            name=op.f("dnc_entries_source_check"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["app.calls.tenant_id", "app.calls.id"],
            name=op.f("dnc_entries_tenant_id_call_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("dnc_entries_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("dnc_entries_pkey")),
        sa.UniqueConstraint("tenant_id", "phone_hmac", name=op.f("dnc_entries_tenant_id_phone_hmac_key")),
        schema="app",
    )

    for table in TABLES:
        enable_tenant_rls(table)
        grant_tenant_table(table)
    grant_platform_resolver_read(
        "phone_numbers",
        ["id", "tenant_id", "e164", "carrier_account_id", "released_at", "inbound_enabled", "inbound_reserve_slots"],
    )
    create_definer("platform.resolve_inbound_number(text)", RESOLVE_INBOUND_NUMBER)
    create_definer("platform.reserve_engine_slot(uuid, uuid, text)", RESERVE_ENGINE_SLOT)


def downgrade() -> None:
    drop_definer("platform.reserve_engine_slot(uuid, uuid, text)")
    drop_definer("platform.resolve_inbound_number(text)")
    for table in reversed(TABLES):
        op.drop_table(table, schema="app")
