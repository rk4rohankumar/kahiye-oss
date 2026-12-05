import json
from datetime import date
from hashlib import sha256
from typing import LiteralString

import psycopg
import pytest
from psycopg.types.json import Jsonb

from kahiye.core.ids import new_id
from kahiye.core.settings import SERVER_DIR

PROFILES_DIR = SERVER_DIR / "src/kahiye/profiles"
HEARTBEAT = "select platform.engine_heartbeat(%s, 'localhost', 'local', %s, %s, 'sha-test', 'test')"
REPLICA = "select env, host, az, state, cap, image_sha, started_at, heartbeat_at from app.engine_replicas"
SLOT = "select released_at, release_reason, updated_at from app.engine_slots where call_id = %s"


def rows(dsn: str, sql: LiteralString, *params: object) -> list[tuple]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(sql, params).fetchall()


def test_platform_settings_seeded_with_spec_values(pg):
    assert rows(
        pg.app_rw_dsn,
        "select singleton, a2p_enforce_from, retention_floor_from, retention_floor_days, platform_dnc_enabled,"
        " media_endpoint_allowlist, engine_default_cap, carrier_limits, sonnet5_live_thinking, default_turn_profile,"
        " rate_card, updated_by from app.platform_settings",
    ) == [
        (
            True,
            date(2026, 11, 17),
            date(2027, 5, 13),
            365,
            True,
            [],
            6,
            {"default": {"max_concurrent": 50, "cps": 2, "inbound_headroom": 10}},
            "disabled",
            {"name": "pstn_v1", "version": 1},
            {},
            None,
        )
    ]
    copy = "insert into app.platform_settings select (jsonb_populate_record(p, %s)).* from app.platform_settings p"
    with psycopg.connect(pg.superuser_dsn) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(copy, (Jsonb({"singleton": False}),))
    with psycopg.connect(pg.superuser_dsn) as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(copy, (Jsonb({}),))


def test_turn_profile_rows_equal_profile_files(pg):
    profiles = [json.loads(path.read_text()) for path in sorted(PROFILES_DIR.glob("*.json"))]
    assert [p["name"] for p in profiles] == ["pstn_a", "pstn_b", "pstn_c", "pstn_v1"]
    assert rows(
        pg.app_rw_dsn, "select name, version, config, status from app.turn_profiles order by name, version"
    ) == [(p["name"], p["version"], p, "active") for p in profiles]


@pytest.mark.parametrize("config", [{"name": "pstn_y", "version": 1}, {"name": "pstn_x", "version": 2}])
def test_turn_profile_config_must_match_key(pg, config):
    with psycopg.connect(pg.superuser_dsn) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into app.turn_profiles (name, version, config) values ('pstn_x', 1, %s)", (Jsonb(config),))


def test_is_platform_dnc_reads_across_tenants_while_app_rw_can_only_insert(pg):
    listed, other = sha256(b"+919000000001").digest(), sha256(b"+919000000002").digest()
    with psycopg.connect(pg.app_rw_dsn, autocommit=True) as conn:
        conn.execute(
            "insert into app.platform_dnc (phone_hmac, reason, source, added_by)"
            " values (%s, 'complaint', 'manual', 'ops')",
            (listed,),
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("select phone_hmac from app.platform_dnc")
        found = conn.execute("select platform.is_platform_dnc(%s), platform.is_platform_dnc(%s)", (listed, other))
        assert found.fetchall() == [(True, False)]


def test_engine_heartbeat_upserts_and_resets_started_at_on_starting(pg):
    with psycopg.connect(pg.app_rw_dsn, autocommit=True) as conn:
        conn.execute(HEARTBEAT, ("h1a", "starting", 6))
        [first] = rows(pg.superuser_dsn, REPLICA)
        conn.execute(HEARTBEAT, ("h1a", "ready", 4))
        [ready] = rows(pg.superuser_dsn, REPLICA)
        conn.execute(HEARTBEAT, ("h1a", "starting", 4))
        [restarted] = rows(pg.superuser_dsn, REPLICA)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("select replica_id from app.engine_replicas")
    assert first[:6] == ("test", "localhost", "local", "starting", 6, "sha-test")
    assert ready[3:5] == ("ready", 4)
    assert ready[6] == first[6] and ready[7] > first[7]
    assert restarted[6] > first[6]


def test_release_engine_slot_is_idempotent_and_checks_reason(pg):
    call_id, other_call_id = new_id(), new_id()
    with (
        psycopg.connect(pg.app_rw_dsn, autocommit=True) as rw,
        psycopg.connect(pg.superuser_dsn, autocommit=True) as su,
    ):
        rw.execute(HEARTBEAT, ("h1a", "ready", 2))
        for call in (call_id, other_call_id):
            su.execute(
                "insert into app.engine_slots (replica_id, call_id, tenant_id, direction)"
                " values ('h1a', %s, %s, 'inbound')",
                (call, new_id()),
            )
        rw.execute("select platform.release_engine_slot(%s, 'completed')", (call_id,))
        [released] = su.execute(SLOT, (call_id,)).fetchall()
        rw.execute("select platform.release_engine_slot(%s, 'leak')", (call_id,))
        assert su.execute(SLOT, (call_id,)).fetchall() == [released]
        assert released[0] is not None and released[1] == "completed"
        with pytest.raises(psycopg.errors.CheckViolation):
            rw.execute("select platform.release_engine_slot(%s, 'bogus')", (other_call_id,))
