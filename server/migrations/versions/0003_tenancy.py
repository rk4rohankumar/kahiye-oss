"""tenancy and configuration tables with RLS, the immutability trigger and tenant definers

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import create_definer, drop_definer, enable_tenant_rls, grant_platform_resolver_read, grant_tenant_table
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = (
    "api_keys",
    "secrets",
    "personas",
    "persona_versions",
    "agents",
    "agent_versions",
    "audio_cache_entries",
)
FORBID_MUTATING_PUBLISHED = """
CREATE FUNCTION app.forbid_mutating_published() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.config IS DISTINCT FROM OLD.config OR NEW.config_hash IS DISTINCT FROM OLD.config_hash THEN
    RAISE EXCEPTION 'published versions are immutable';
  END IF;
  RETURN NEW;
END $$
"""
LIST_TENANTS = """
CREATE FUNCTION platform.list_tenants(statuses text[] DEFAULT ARRAY['active','suspended','frozen']) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$ SELECT t.id FROM app.tenants t WHERE t.status = ANY (list_tenants.statuses) ORDER BY t.id $$
"""
RESOLVE_API_KEY = """
CREATE FUNCTION platform.resolve_api_key(prefix text)
RETURNS TABLE (tenant_id uuid, key_id uuid, secret_hash bytea, scopes text[], revoked_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT k.tenant_id, k.id, k.secret_hash, k.scopes, k.revoked_at FROM app.api_keys k
   WHERE k.prefix = resolve_api_key.prefix
$$
"""
DEFERRED_FKS = (
    ("tenants_id_default_agent_id_fkey", "tenants", "agents", ["id", "default_agent_id"]),
    ("personas_tenant_id_current_version_id_fkey", "personas", "persona_versions", ["tenant_id", "current_version_id"]),
    ("agents_tenant_id_current_version_id_fkey", "agents", "agent_versions", ["tenant_id", "current_version_id"]),
)


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("legal_name", sa.Text(), nullable=False),
        sa.Column("sector", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("default_locale", sa.Text(), nullable=False),
        sa.Column("default_agent_id", sa.Uuid(), nullable=False),
        sa.Column("india_only_processing", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("dlt_pe_id", sa.Text(), nullable=True),
        sa.Column("dlt_tm_id", sa.Text(), nullable=True),
        sa.Column("telemarketer_mode", sa.Text(), server_default="tenant_is_tm", nullable=False),
        sa.Column("sender_registration_ref", sa.Text(), nullable=True),
        sa.Column("internal", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("ruleset_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "settings", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "sector IN ('bfsi', 'utilities', 'logistics', 'govt', 'other')",
            name=op.f("tenants_sector_check"),
        ),
        sa.CheckConstraint("status IN ('active', 'suspended', 'frozen')", name=op.f("tenants_status_check")),
        sa.CheckConstraint(
            "telemarketer_mode IN ('tenant_is_tm', 'platform_as_tm')", name=op.f("tenants_telemarketer_mode_check")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("tenants_pkey")),
        sa.UniqueConstraint("slug", name=op.f("tenants_slug_key")),
        schema="app",
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("prefix", sa.Text(), nullable=False),
        sa.Column("secret_hash", sa.LargeBinary(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "cardinality(scopes) > 0 AND scopes <@ ARRAY['calls:write', 'contacts:write', 'compliance:write',"
            " 'config:write', 'read', 'builder:test']",
            name=op.f("api_keys_scopes_check"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("api_keys_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("api_keys_pkey")),
        sa.UniqueConstraint("prefix", name=op.f("api_keys_prefix_key")),
        schema="app",
    )
    op.create_table(
        "secrets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("kms_key_id", sa.Text(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('lookup', 'tool', 'webhook', 'carrier', 'signing')", name=op.f("secrets_purpose_check")
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("secrets_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("secrets_pkey")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("secrets_tenant_id_id_key")),
        sa.UniqueConstraint("tenant_id", "name", name=op.f("secrets_tenant_id_name_key")),
        schema="app",
    )
    for parent, versions, parent_id in (
        ("personas", "persona_versions", "persona_id"),
        ("agents", "agent_versions", "agent_id"),
    ):
        op.create_table(
            parent,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.Uuid(), nullable=False),
            sa.Column("slug", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("draft_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
            sa.Column("current_version_id", sa.Uuid(), nullable=True),
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f(f"{parent}_tenant_id_fkey")),
            sa.PrimaryKeyConstraint("id", name=op.f(f"{parent}_pkey")),
            sa.UniqueConstraint("tenant_id", "id", name=op.f(f"{parent}_tenant_id_id_key")),
            sa.UniqueConstraint("tenant_id", "slug", name=op.f(f"{parent}_tenant_id_slug_key")),
            schema="app",
        )
        op.create_table(
            versions,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.Uuid(), nullable=False),
            sa.Column(parent_id, sa.Uuid(), nullable=False),
            sa.Column("version_no", sa.Integer(), nullable=False),
            sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("config_hash", sa.Text(), nullable=False),
            sa.Column("published_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("published_by", sa.Uuid(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.CheckConstraint("config_hash ~ '^sha256:[0-9a-f]{64}$'", name=op.f(f"{versions}_config_hash_check")),
            sa.CheckConstraint("version_no >= 1", name=op.f(f"{versions}_version_no_check")),
            sa.ForeignKeyConstraint(
                ["tenant_id", parent_id],
                [f"app.{parent}.tenant_id", f"app.{parent}.id"],
                name=op.f(f"{versions}_tenant_id_{parent_id}_fkey"),
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f(f"{versions}_tenant_id_fkey")),
            sa.PrimaryKeyConstraint("id", name=op.f(f"{versions}_pkey")),
            sa.UniqueConstraint("tenant_id", "id", name=op.f(f"{versions}_tenant_id_id_key")),
            sa.UniqueConstraint(
                "tenant_id", parent_id, "version_no", name=op.f(f"{versions}_tenant_id_{parent_id}_version_no_key")
            ),
            schema="app",
        )
    op.create_table(
        "audio_cache_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("locale", sa.Text(), nullable=False),
        sa.Column("persona_version_id", sa.Uuid(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("format IN ('ulaw8k', 'wav8k')", name=op.f("audio_cache_entries_format_check")),
        sa.CheckConstraint(
            "kind IN ('disclosure', 'greeting', 'tool_filler', 'ttft_filler', 'apology', 'closing',"
            " 'recording_stopped', 'busy_line', 'fallback_apology')",
            name=op.f("audio_cache_entries_kind_check"),
        ),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name=op.f("audio_cache_entries_status_check")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "persona_version_id"],
            ["app.persona_versions.tenant_id", "app.persona_versions.id"],
            name=op.f("audio_cache_entries_tenant_id_persona_version_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("audio_cache_entries_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("audio_cache_entries_pkey")),
        sa.UniqueConstraint(
            "tenant_id", "persona_version_id", "cache_key", "format", name="audio_cache_entries_entry_key"
        ),
        schema="app",
    )
    for name, source, referent, columns in DEFERRED_FKS:
        op.create_foreign_key(
            name,
            source,
            referent,
            columns,
            ["tenant_id", "id"],
            source_schema="app",
            referent_schema="app",
            deferrable=True,
            initially="DEFERRED",
        )

    enable_tenant_rls("tenants", key="id")
    grant_tenant_table("tenants")
    grant_platform_resolver_read("tenants", ["id", "status"])
    for table in TENANT_TABLES:
        enable_tenant_rls(table)
        grant_tenant_table(table)
    grant_platform_resolver_read("api_keys", ["id", "tenant_id", "prefix", "secret_hash", "scopes", "revoked_at"])

    op.execute(FORBID_MUTATING_PUBLISHED)
    for table in ("persona_versions", "agent_versions"):
        op.execute(
            f"CREATE TRIGGER {table}_forbid_mutating_published BEFORE UPDATE ON app.{table}"
            " FOR EACH ROW EXECUTE FUNCTION app.forbid_mutating_published()"
        )

    create_definer("platform.list_tenants(text[])", LIST_TENANTS)
    create_definer("platform.resolve_api_key(text)", RESOLVE_API_KEY)


def downgrade() -> None:
    drop_definer("platform.resolve_api_key(text)")
    drop_definer("platform.list_tenants(text[])")
    for name, source, _, _ in DEFERRED_FKS:
        op.drop_constraint(name, source, schema="app", type_="foreignkey")
    for table in ("audio_cache_entries", "agent_versions", "agents", "persona_versions", "personas", "secrets"):
        op.drop_table(table, schema="app")
    op.drop_table("api_keys", schema="app")
    op.drop_table("tenants", schema="app")
    op.execute("DROP FUNCTION app.forbid_mutating_published()")
