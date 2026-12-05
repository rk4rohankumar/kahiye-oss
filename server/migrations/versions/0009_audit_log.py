"""append-only audit_log

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import enable_tenant_rls
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=True),
        sa.Column("before", postgresql.JSONB(), nullable=True),
        sa.Column("after", postgresql.JSONB(), nullable=True),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "actor_kind IN ('user', 'api_key', 'platform_admin', 'system')", name=op.f("audit_log_actor_kind_check")
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("audit_log_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("audit_log_pkey")),
        schema="app",
    )
    op.create_index(
        "audit_log_tenant_created_idx",
        "audit_log",
        ["tenant_id", sa.text("created_at DESC"), sa.text("id DESC")],
        schema="app",
    )
    enable_tenant_rls("audit_log")
    op.execute("GRANT SELECT, INSERT ON app.audit_log TO app_rw")
    op.execute("GRANT SELECT ON app.audit_log TO ops_ro")


def downgrade() -> None:
    op.drop_table("audit_log", schema="app")
