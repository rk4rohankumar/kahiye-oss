"""routing_rules, contact_attributes, one lookup integration per tenant and integrations.last_auth_alert_at

Revision ID: 0010
Revises: 0009
Create Date: 2026-10-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from rls import enable_tenant_rls, grant_tenant_table
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "routing_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("conditions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("persona_id", sa.Uuid(), nullable=True),
        sa.Column(
            "variables", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "agent_id"],
            ["app.agents.tenant_id", "app.agents.id"],
            name=op.f("routing_rules_tenant_id_agent_id_fkey"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "persona_id"],
            ["app.personas.tenant_id", "app.personas.id"],
            name=op.f("routing_rules_tenant_id_persona_id_fkey"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("routing_rules_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("routing_rules_pkey")),
        sa.UniqueConstraint(
            "tenant_id",
            "position",
            name=op.f("routing_rules_tenant_id_position_key"),
            deferrable=True,
            initially="DEFERRED",
        ),
        schema="app",
    )
    op.create_table(
        "contact_attributes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("enum_values", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("prompt_visible", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sensitive", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("pii", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "type IN ('string', 'number', 'boolean', 'enum', 'date')", name=op.f("contact_attributes_type_check")
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["app.tenants.id"], name=op.f("contact_attributes_tenant_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("contact_attributes_pkey")),
        sa.UniqueConstraint("tenant_id", "key", name=op.f("contact_attributes_tenant_id_key_key")),
        schema="app",
    )
    for table in ("routing_rules", "contact_attributes"):
        enable_tenant_rls(table)
        grant_tenant_table(table)
    op.add_column(
        "integrations", sa.Column("last_auth_alert_at", sa.DateTime(timezone=True), nullable=True), schema="app"
    )
    op.create_index(
        "integrations_one_lookup",
        "integrations",
        ["tenant_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("kind = 'lookup'"),
    )


def downgrade() -> None:
    op.drop_index("integrations_one_lookup", table_name="integrations", schema="app")
    op.drop_column("integrations", "last_auth_alert_at", schema="app")
    op.drop_table("contact_attributes", schema="app")
    op.drop_table("routing_rules", schema="app")
