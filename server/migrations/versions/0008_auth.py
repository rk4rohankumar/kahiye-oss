"""auth tables, memberships, the users foreign keys and platform.user_memberships

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import create_definer, drop_definer, enable_tenant_rls, grant_platform_resolver_read, grant_tenant_table
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTH_TABLES = ("user_credentials", "user_sessions", "auth_tokens", "auth_throttle")
AUTHORS = (("api_keys", "created_by"), ("persona_versions", "published_by"), ("agent_versions", "published_by"))
USER_MEMBERSHIPS_SIGNATURE = "platform.user_memberships(uuid)"
USER_MEMBERSHIPS = """
CREATE FUNCTION platform.user_memberships(p_user_id uuid)
RETURNS TABLE (tenant_id uuid, slug text, role text, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT m.tenant_id, t.slug, m.role, t.status FROM app.memberships m
    JOIN app.tenants t ON t.id = m.tenant_id
   WHERE m.user_id = p_user_id
   ORDER BY t.slug
$$
"""


def now_column(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="invited", nullable=False),
        sa.Column("is_platform_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        now_column("created_at"),
        now_column("updated_at"),
        sa.CheckConstraint("email = lower(btrim(email))", name=op.f("users_email_check")),
        sa.CheckConstraint("status IN ('invited', 'active', 'disabled')", name=op.f("users_status_check")),
        sa.PrimaryKeyConstraint("id", name=op.f("users_pkey")),
        sa.UniqueConstraint("email", name=op.f("users_email_key")),
        schema="app",
    )
    op.create_table(
        "user_credentials",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("failed_login_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lockout_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("totp_secret_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True),
        now_column("created_at"),
        now_column("updated_at"),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], name=op.f("user_credentials_user_id_fkey")),
        sa.PrimaryKeyConstraint("user_id", name=op.f("user_credentials_pkey")),
        schema="app",
    )
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("idle_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.Column("mfa_verified_at", sa.DateTime(timezone=True), nullable=True),
        now_column("created_at"),
        now_column("updated_at"),
        sa.CheckConstraint(
            "revoked_reason IN ('logout', 'password_changed', 'password_reset', 'user_revoked')",
            name=op.f("user_sessions_revoked_reason_check"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], name=op.f("user_sessions_user_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("user_sessions_pkey")),
        sa.UniqueConstraint("token_hash", name=op.f("user_sessions_token_hash_key")),
        schema="app",
    )
    op.create_index("user_sessions_user_id_idx", "user_sessions", ["user_id"], schema="app")
    op.create_table(
        "auth_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        now_column("created_at"),
        now_column("updated_at"),
        sa.CheckConstraint("kind IN ('invite', 'password_reset')", name=op.f("auth_tokens_kind_check")),
        sa.ForeignKeyConstraint(["created_by"], ["app.users.id"], name=op.f("auth_tokens_created_by_fkey")),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], name=op.f("auth_tokens_user_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("auth_tokens_pkey")),
        sa.UniqueConstraint("token_hash", name=op.f("auth_tokens_token_hash_key")),
        schema="app",
    )
    op.create_index("auth_tokens_user_id_idx", "auth_tokens", ["user_id"], schema="app")
    op.create_table(
        "auth_throttle",
        sa.Column("bucket_key", sa.Text(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        now_column("created_at"),
        now_column("updated_at"),
        sa.PrimaryKeyConstraint("bucket_key", name=op.f("auth_throttle_pkey")),
        schema="app",
    )
    op.create_table(
        "memberships",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        now_column("created_at"),
        now_column("updated_at"),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'analyst', 'viewer')", name=op.f("memberships_role_check")
        ),
        sa.ForeignKeyConstraint(["created_by"], ["app.users.id"], name=op.f("memberships_created_by_fkey")),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("memberships_tenant_id_fkey")),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], name=op.f("memberships_user_id_fkey")),
        sa.PrimaryKeyConstraint("tenant_id", "user_id", name=op.f("memberships_pkey")),
        schema="app",
    )
    op.create_index("memberships_user_id_idx", "memberships", ["user_id"], schema="app")

    op.execute("GRANT SELECT, INSERT, UPDATE ON app.users TO app_auth")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON app.{', app.'.join(AUTH_TABLES)} TO app_auth")
    op.execute("GRANT SELECT (id, email, display_name, status, is_platform_admin) ON app.users TO app_rw")
    enable_tenant_rls("memberships")
    grant_tenant_table("memberships")
    grant_platform_resolver_read("memberships", ["tenant_id", "user_id", "role"])
    op.execute("GRANT SELECT (slug) ON app.tenants TO platform_resolver")

    for table, column in AUTHORS:
        op.create_foreign_key(
            f"{table}_{column}_fkey", table, "users", [column], ["id"], source_schema="app", referent_schema="app"
        )
    create_definer(USER_MEMBERSHIPS_SIGNATURE, USER_MEMBERSHIPS)


def downgrade() -> None:
    drop_definer(USER_MEMBERSHIPS_SIGNATURE)
    for table, column in AUTHORS:
        op.drop_constraint(f"{table}_{column}_fkey", table, schema="app", type_="foreignkey")
    op.execute("REVOKE SELECT (slug) ON app.tenants FROM platform_resolver")
    op.drop_table("memberships", schema="app")
    op.drop_table("auth_throttle", schema="app")
    op.drop_table("auth_tokens", schema="app")
    op.drop_table("user_sessions", schema="app")
    op.drop_table("user_credentials", schema="app")
    op.drop_table("users", schema="app")
