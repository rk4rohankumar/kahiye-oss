from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from factories import CONFIG_HASH, insert_row, insert_tenant
from psycopg.types.json import Jsonb
from rls_checks import tenant_tables
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_migrations import head

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.migrate import current_revision, migrate

NOW = datetime(2026, 10, 10, 10, 0, tzinfo=UTC)
NEW_COLUMNS = (
    "select table_name || '.' || column_name from information_schema.columns where table_schema = 'app'"
    " and (table_name, column_name) in (('calls', 'next_action'), ('tenants', 'fallback_xml_hash'))"
    " order by 1"
)
NEW_TABLES = (
    "select tablename from pg_tables where schemaname = 'app' and tablename in ('integrations', 'webhook_deliveries')"
)
VERSION_COLUMNS = {
    "id": "gen_random_uuid()",
    "tenant_id": "gen_random_uuid()",
    "version_no": "version_no + 1",
    "config": "'{\"schema_version\": 2}'::jsonb",
    "config_hash": f"'sha256:{'1' * 64}'",
    "published_at": "now() - interval '1 day'",
    "published_by": "gen_random_uuid()",
    "created_at": "now() - interval '1 day'",
}


def insert_integration(conn: psycopg.Connection, tenant_id, **columns) -> object:
    values = {"id": new_id(), "tenant_id": tenant_id, "kind": "webhook", "url": "https://hooks.example.test/kahiye"}
    values |= columns
    insert_row(conn, "integrations", **values)
    return values["id"]


def insert_delivery(conn: psycopg.Connection, tenant_id, integration_id, **columns) -> object:
    values = {
        "id": new_id(),
        "tenant_id": tenant_id,
        "event_id": "evt_" + new_id().hex[:20],
        "integration_id": integration_id,
        "event_type": "call.escalated",
        "payload_ref": Jsonb({"call_id": str(new_id()), "event_seq": 1}),
        "queue": "urgent",
    } | columns
    insert_row(conn, "webhook_deliveries", **values)
    return values["id"]


def insert_audio(conn: psycopg.Connection, rows, kind: str) -> None:
    conn.execute(
        "insert into app.audio_cache_entries (id, tenant_id, cache_key, kind, locale, persona_version_id, format,"
        " object_key) values (%s, %s, %s, %s, 'hi-IN', %s, 'ulaw8k', 'k.ulaw')",
        (new_id(), rows.tenant_id, kind, kind, rows.persona_version_id),
    )


async def test_upgrade_and_downgrade_round_trip(pg, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    with psycopg.connect(pg.superuser_dsn) as conn:
        for kind in ("disclosure", "escalation_handoff", "escalation_alerted"):
            insert_audio(conn, rows, kind)
    migrate(pg.settings, to="0006")
    try:
        with psycopg.connect(pg.superuser_dsn) as conn:
            assert conn.execute("select kind from app.audio_cache_entries").fetchall() == [("disclosure",)]
            assert conn.execute(NEW_TABLES).fetchall() == []
            assert conn.execute(NEW_COLUMNS).fetchall() == []
            [(guard,)] = conn.execute("select prosrc from pg_proc where proname = 'forbid_mutating_published'")
            assert "NEW.config IS DISTINCT FROM OLD.config" in guard
    finally:
        migrate(pg.settings, to="head")
    assert current_revision(pg.owner_dsn) == head(pg)
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert sorted(conn.execute(NEW_TABLES).fetchall()) == [("integrations",), ("webhook_deliveries",)]
        assert conn.execute(NEW_COLUMNS).fetchall() == [("calls.next_action",), ("tenants.fallback_xml_hash",)]


def test_new_tables_have_rls_and_grants(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        tables = tenant_tables(conn)
        grants = conn.execute(
            "select table_name, privilege_type from information_schema.role_table_grants"
            " where grantee = 'app_rw' and table_name in ('integrations', 'webhook_deliveries') order by 1, 2"
        ).fetchall()
    assert {"integrations", "webhook_deliveries"} <= set(tables)
    assert grants == [
        (t, p) for t in ("integrations", "webhook_deliveries") for p in sorted(("SELECT", "INSERT", "UPDATE", "DELETE"))
    ]


@pytest.mark.parametrize("column", sorted(VERSION_COLUMNS))
@pytest.mark.parametrize("table", ["persona_versions", "agent_versions"])
async def test_published_versions_refuse_every_update_and_delete(rw_engine, table, column):
    rows = await insert_tenant(rw_engine, slug="acme")
    with pytest.raises(DBAPIError, match="published versions are immutable"):
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(text(f"update app.{table} set {column} = {VERSION_COLUMNS[column]}"))
    with pytest.raises(DBAPIError, match="published versions are immutable"):
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(text(f"delete from app.{table}"))
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        assert (await conn.execute(text(f"update app.{table} set config = config"))).rowcount == 1


@pytest.mark.parametrize(
    ("parent", "versions", "parent_id"),
    [("agents", "agent_versions", "agent_id"), ("personas", "persona_versions", "persona_id")],
)
async def test_current_version_must_belong_to_the_same_agent(rw_engine, parent, versions, parent_id):
    rows = await insert_tenant(rw_engine, slug="acme")
    other, version = new_id(), new_id()
    own_version = rows.agent_version_id if parent == "agents" else rows.persona_version_id
    async with tenant_tx(rw_engine, rows.tenant_id) as conn:
        await conn.execute(
            text(
                f"insert into app.{parent} (id, tenant_id, slug, name, draft_config)"
                " values (:id, :t, 'other', 'Other', '{}')"
            ),
            {"id": other, "t": rows.tenant_id},
        )
        await conn.execute(
            text(
                f"insert into app.{versions} (id, tenant_id, {parent_id}, version_no, config, config_hash)"
                " values (:id, :t, :p, 1, '{}', :h)"
            ),
            {"id": version, "t": rows.tenant_id, "p": other, "h": CONFIG_HASH},
        )
        await conn.execute(
            text(f"update app.{parent} set current_version_id = :v where id = :p"), {"v": version, "p": other}
        )
    with pytest.raises(DBAPIError, match=f"{parent}_tenant_id_id_current_version_id_fkey") as caught:
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(
                text(f"update app.{parent} set current_version_id = :v where id = :p"), {"v": own_version, "p": other}
            )
    assert isinstance(caught.value.orig, psycopg.errors.ForeignKeyViolation)


@pytest.mark.parametrize(
    ("versions", "parent_id"), [("agent_versions", "agent_id"), ("persona_versions", "persona_id")]
)
async def test_version_unique_keys_and_version_no_check(pg, rw_engine, versions, parent_id):
    rows = await insert_tenant(rw_engine, slug="acme")
    parent = rows.agent_id if parent_id == "agent_id" else rows.persona_id
    version = {"tenant_id": rows.tenant_id, parent_id: parent, "config": Jsonb({}), "config_hash": CONFIG_HASH}
    with psycopg.connect(pg.superuser_dsn) as conn:
        with pytest.raises(psycopg.errors.UniqueViolation, match=f"{versions}_tenant_id_{parent_id}_version_no_key"):
            insert_row(conn, versions, id=new_id(), version_no=1, **version)
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation, match=f"{versions}_version_no_check"):
            insert_row(conn, versions, id=new_id(), version_no=0, **version)
        conn.rollback()
        [(keys,)] = conn.execute(
            "select array_agg(conname::text) from pg_constraint where conrelid = %s::regclass and contype = 'u'",
            (f"app.{versions}",),
        ).fetchall()
    assert set(keys) == {
        f"{versions}_tenant_id_id_key",
        f"{versions}_tenant_id_{parent_id}_id_key",
        f"{versions}_tenant_id_{parent_id}_version_no_key",
    }


async def test_due_deliveries_cap_per_integration(pg, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    with psycopg.connect(pg.superuser_dsn) as conn:
        busy = insert_integration(conn, rows.tenant_id)
        idle = insert_integration(conn, rows.tenant_id)
        insert_delivery(conn, rows.tenant_id, busy, status="delivering")
        due_busy = [
            insert_delivery(conn, rows.tenant_id, busy, next_attempt_at=NOW - timedelta(minutes=m)) for m in (3, 2)
        ]
        due_idle = [
            insert_delivery(conn, rows.tenant_id, idle, queue="webhooks", next_attempt_at=NOW - timedelta(minutes=m))
            for m in (5, 4, 1)
        ]
        insert_delivery(conn, rows.tenant_id, idle, next_attempt_at=NOW + timedelta(minutes=1))
        insert_delivery(conn, rows.tenant_id, idle, status="failed", next_attempt_at=NOW - timedelta(hours=1))
        conn.commit()
    async with rw_engine.begin() as conn:
        due = (
            await conn.execute(
                text("select id, tenant_id, queue from platform.due_webhook_deliveries(:now, 2)"), {"now": NOW}
            )
        ).all()
    assert [tuple(row) for row in due] == [
        (due_idle[0], rows.tenant_id, "webhooks"),
        (due_idle[1], rows.tenant_id, "webhooks"),
        (due_busy[0], rows.tenant_id, "urgent"),
    ]


async def test_stale_deliveries_are_delivering_rows_not_updated_since(pg, rw_engine):
    rows = await insert_tenant(rw_engine, slug="acme")
    with psycopg.connect(pg.superuser_dsn) as conn:
        integration = insert_integration(conn, rows.tenant_id)
        stale = insert_delivery(
            conn, rows.tenant_id, integration, status="delivering", updated_at=NOW - timedelta(minutes=2)
        )
        insert_delivery(conn, rows.tenant_id, integration, status="delivering", updated_at=NOW)
        insert_delivery(conn, rows.tenant_id, integration, status="pending", updated_at=NOW - timedelta(minutes=2))
        conn.commit()
    async with rw_engine.begin() as conn:
        found = (
            await conn.execute(
                text("select id, tenant_id from platform.stale_webhook_deliveries(:before)"),
                {"before": NOW - timedelta(seconds=60)},
            )
        ).all()
    assert [tuple(row) for row in found] == [(stale, rows.tenant_id)]


@pytest.mark.parametrize(
    ("table", "columns", "constraint"),
    [
        ("webhook_deliveries", {"event_id": "evt_ABC"}, "webhook_deliveries_event_id_check"),
        ("webhook_deliveries", {"event_id": "evt_" + "a" * 21}, "webhook_deliveries_event_id_check"),
        ("webhook_deliveries", {"queue": "audio"}, "webhook_deliveries_queue_check"),
        ("webhook_deliveries", {"status": "sent"}, "webhook_deliveries_status_check"),
        ("integrations", {"kind": "tool"}, "integrations_kind_check"),
        ("integrations", {"timeout_ms": 10_001}, "integrations_timeout_ms_check"),
        ("integrations", {"timeout_ms": 0}, "integrations_timeout_ms_check"),
        (
            "integrations",
            {"signing_secret_ids": [new_id(), new_id(), new_id()]},
            "integrations_signing_secret_ids_check",
        ),
        ("tenants", {"fallback_xml_hash": "sha256:XYZ"}, "tenants_fallback_xml_hash_check"),
    ],
)
async def test_delivery_event_id_and_enums_are_checked(pg, rw_engine, table, columns, constraint):
    rows = await insert_tenant(rw_engine, slug="acme")
    with psycopg.connect(pg.superuser_dsn) as conn:
        integration = insert_integration(conn, rows.tenant_id)
        insert_delivery(conn, rows.tenant_id, integration)
        conn.execute("update app.tenants set fallback_xml_hash = %s", (f"sha256:{'a' * 64}",))
        conn.commit()
        with pytest.raises(psycopg.errors.CheckViolation, match=constraint):
            if table == "webhook_deliveries":
                insert_delivery(conn, rows.tenant_id, integration, **columns)
            elif table == "integrations":
                insert_integration(conn, rows.tenant_id, **columns)
            else:
                conn.execute("update app.tenants set fallback_xml_hash = %s", (columns["fallback_xml_hash"],))


@pytest.mark.parametrize("kind", ["escalation_handoff", "escalation_alerted"])
async def test_escalation_lines_are_audio_cache_kinds(pg, rw_engine, kind):
    rows = await insert_tenant(rw_engine, slug="acme")
    with psycopg.connect(pg.superuser_dsn) as conn:
        insert_audio(conn, rows, kind)
        assert conn.execute("select count(*) from app.audio_cache_entries where kind = %s", (kind,)).fetchone() == (1,)
