"""platform tables, seeds and the platform definer functions

Revision ID: 0001
Revises:
Create Date: 2026-09-27
"""

import json
from collections.abc import Sequence
from datetime import date
from importlib.resources import files

import sqlalchemy as sa
from alembic import op
from rls import create_definer, drop_definer
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROFILES = ("pstn_a", "pstn_b", "pstn_c")
IS_PLATFORM_DNC = """
CREATE FUNCTION platform.is_platform_dnc(phone_hmac bytea) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$ SELECT EXISTS (SELECT 1 FROM app.platform_dnc d WHERE d.phone_hmac = is_platform_dnc.phone_hmac) $$
"""
ENGINE_HEARTBEAT = """
CREATE FUNCTION platform.engine_heartbeat(
  replica_id text, host text, az text, state text, cap integer, image_sha text, env text
) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  INSERT INTO app.engine_replicas AS r (replica_id, env, host, az, state, cap, image_sha)
  VALUES (engine_heartbeat.replica_id, engine_heartbeat.env, engine_heartbeat.host, engine_heartbeat.az,
          engine_heartbeat.state, engine_heartbeat.cap, engine_heartbeat.image_sha)
  ON CONFLICT (replica_id) DO UPDATE SET env = excluded.env, host = excluded.host, az = excluded.az,
    state = excluded.state, cap = excluded.cap, image_sha = excluded.image_sha, heartbeat_at = now(),
    updated_at = now(), started_at = CASE WHEN excluded.state = 'starting' THEN now() ELSE r.started_at END
$$
"""
RELEASE_ENGINE_SLOT = """
CREATE FUNCTION platform.release_engine_slot(call_id uuid, reason text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  UPDATE app.engine_slots s SET released_at = now(), release_reason = release_engine_slot.reason, updated_at = now()
   WHERE s.call_id = release_engine_slot.call_id AND s.released_at IS NULL
$$
"""


def upgrade() -> None:
    op.create_table(
        "engine_replicas",
        sa.Column("replica_id", sa.Text(), nullable=False),
        sa.Column("env", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("az", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("cap", sa.Integer(), nullable=False),
        sa.Column("image_sha", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "state IN ('starting', 'ready', 'draining', 'stopped')", name=op.f("engine_replicas_state_check")
        ),
        sa.CheckConstraint("cap >= 0", name=op.f("engine_replicas_cap_check")),
        sa.PrimaryKeyConstraint("replica_id", name=op.f("engine_replicas_pkey")),
        schema="app",
    )
    op.create_table(
        "platform_dnc",
        sa.Column("phone_hmac", sa.LargeBinary(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=True),
        sa.Column("added_by", sa.Text(), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("phone_hmac", name=op.f("platform_dnc_pkey")),
        schema="app",
    )
    platform_settings = op.create_table(
        "platform_settings",
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("a2p_enforce_from", sa.Date(), nullable=False),
        sa.Column("retention_floor_from", sa.Date(), nullable=False),
        sa.Column("retention_floor_days", sa.Integer(), nullable=False),
        sa.Column("platform_dnc_enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "media_endpoint_allowlist",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("engine_default_cap", sa.Integer(), nullable=False),
        sa.Column("carrier_limits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sonnet5_live_thinking", sa.Text(), nullable=False),
        sa.Column("default_turn_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "rate_card", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "sonnet5_live_thinking IN ('disabled', 'adaptive_low')",
            name=op.f("platform_settings_sonnet5_live_thinking_check"),
        ),
        sa.CheckConstraint("singleton", name=op.f("platform_settings_singleton_check")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("platform_settings_pkey")),
        schema="app",
    )
    turn_profiles = op.create_table(
        "turn_profiles",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "config->>'name' = name AND (config->>'version')::int = version",
            name=op.f("turn_profiles_config_matches_key_check"),
        ),
        sa.CheckConstraint("status IN ('active', 'retired')", name=op.f("turn_profiles_status_check")),
        sa.PrimaryKeyConstraint("name", "version", name=op.f("turn_profiles_pkey")),
        schema="app",
    )
    op.create_table(
        "engine_slots",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("replica_id", sa.Text(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("direction IN ('inbound', 'outbound', 'web')", name=op.f("engine_slots_direction_check")),
        sa.CheckConstraint(
            "release_reason IN ('completed', 'not_connected', 'leak', 'unclaimed', 'engine_crash', 'replica_restart')",
            name=op.f("engine_slots_release_reason_check"),
        ),
        sa.ForeignKeyConstraint(
            ["replica_id"], ["app.engine_replicas.replica_id"], name=op.f("engine_slots_replica_id_fkey")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("engine_slots_pkey")),
        schema="app",
    )
    op.create_index(
        "engine_slots_open_call_key",
        "engine_slots",
        ["call_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("released_at IS NULL"),
    )

    op.execute("GRANT SELECT, UPDATE ON app.platform_settings TO app_rw")
    op.execute("GRANT INSERT ON app.platform_dnc TO app_rw")
    op.execute("GRANT SELECT ON app.turn_profiles TO app_rw")
    op.execute(
        "GRANT SELECT ON app.platform_settings, app.platform_dnc, app.engine_replicas, app.engine_slots,"
        " app.turn_profiles TO ops_ro"
    )
    op.execute("GRANT SELECT (phone_hmac) ON app.platform_dnc TO platform_resolver")
    op.execute("GRANT SELECT, INSERT, UPDATE ON app.engine_replicas, app.engine_slots TO platform_resolver")

    op.bulk_insert(
        platform_settings,
        [
            {
                "a2p_enforce_from": date(2026, 11, 17),
                "retention_floor_from": date(2027, 5, 13),
                "retention_floor_days": 365,
                "platform_dnc_enabled": True,
                "media_endpoint_allowlist": [],
                "engine_default_cap": 6,
                "carrier_limits": {"default": {"max_concurrent": 50, "cps": 2, "inbound_headroom": 10}},
                "sonnet5_live_thinking": "disabled",
                "default_turn_profile": {"name": "pstn_c", "version": 1},
                "rate_card": {},
            }
        ],
    )
    profiles = [json.loads((files("kahiye") / "profiles" / f"{name}.json").read_text()) for name in PROFILES]
    op.bulk_insert(turn_profiles, [{"name": p["name"], "version": p["version"], "config": p} for p in profiles])

    create_definer("platform.is_platform_dnc(bytea)", IS_PLATFORM_DNC)
    create_definer("platform.engine_heartbeat(text, text, text, text, integer, text, text)", ENGINE_HEARTBEAT)
    create_definer("platform.release_engine_slot(uuid, text)", RELEASE_ENGINE_SLOT)


def downgrade() -> None:
    drop_definer("platform.release_engine_slot(uuid, text)")
    drop_definer("platform.engine_heartbeat(text, text, text, text, integer, text, text)")
    drop_definer("platform.is_platform_dnc(bytea)")
    op.drop_table("engine_slots", schema="app")
    op.drop_table("turn_profiles", schema="app")
    op.drop_table("platform_settings", schema="app")
    op.drop_table("platform_dnc", schema="app")
    op.drop_table("engine_replicas", schema="app")
