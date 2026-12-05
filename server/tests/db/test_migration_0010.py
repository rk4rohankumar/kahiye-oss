import psycopg
import pytest
from factories import TenantRows, insert_tenant
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.migrate import migrate

NEW_TABLES = (
    "select tablename from pg_tables where schemaname = 'app'"
    " and tablename in ('routing_rules', 'contact_attributes') order by 1"
)
NEW_COLUMN = (
    "select count(*) from information_schema.columns where table_schema = 'app'"
    " and table_name = 'integrations' and column_name = 'last_auth_alert_at'"
)
LOOKUP_INDEX = "select count(*) from pg_indexes where schemaname = 'app' and indexname = 'integrations_one_lookup'"
INSERT_RULE = (
    "insert into app.routing_rules (id, tenant_id, position, name, enabled, conditions, agent_id, persona_id)"
    " values (:id, :t, :position, :name, true,"
    ' \'{"field": "call.direction", "op": "eq", "value": "inbound"}\', :agent, :persona)'
)
INSERT_ATTRIBUTE = (
    "insert into app.contact_attributes (id, tenant_id, key, type, label) values (:id, :t, 'plan', 'string', 'Plan')"
)
INSERT_INTEGRATION = (
    "insert into app.integrations (id, tenant_id, kind, url) values (:id, :t, :kind, 'https://hooks.example.test/x')"
)


@pytest.fixture
async def tenant(rw_engine) -> TenantRows:
    return await insert_tenant(rw_engine, slug="acme")


@pytest.fixture
async def two_tenants(rw_engine) -> tuple[TenantRows, TenantRows]:
    return await insert_tenant(rw_engine, slug="acme"), await insert_tenant(rw_engine, slug="globex")


def rule(rows: TenantRows, position: int, name: str, **overrides) -> dict:
    return {
        "id": new_id(),
        "t": rows.tenant_id,
        "position": position,
        "name": name,
        "agent": rows.agent_id,
        "persona": rows.persona_id,
    } | overrides


async def test_routing_rules_and_attributes_are_tenant_isolated(rw_engine, two_tenants):
    a, b = two_tenants
    async with tenant_tx(rw_engine, a.tenant_id) as conn:
        await conn.execute(text(INSERT_RULE), rule(a, 1, "VIP"))
        await conn.execute(text(INSERT_ATTRIBUTE), {"id": new_id(), "t": a.tenant_id})
    async with tenant_tx(rw_engine, b.tenant_id) as conn:
        for table in ("routing_rules", "contact_attributes"):
            assert (await conn.execute(text(f"select count(*) from app.{table}"))).scalar_one() == 0, table
    async with tenant_tx(rw_engine, a.tenant_id) as conn:
        for table in ("routing_rules", "contact_attributes"):
            assert (await conn.execute(text(f"select count(*) from app.{table}"))).scalar_one() == 1, table


async def test_rule_positions_swap_inside_one_transaction(rw_engine, tenant):
    first, second = rule(tenant, 1, "first"), rule(tenant, 2, "second")
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(text(INSERT_RULE), first)
        await conn.execute(text(INSERT_RULE), second)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(text("update app.routing_rules set position = 2 where id = :id"), {"id": first["id"]})
        await conn.execute(text("update app.routing_rules set position = 1 where id = :id"), {"id": second["id"]})
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        names = (await conn.execute(text("select name from app.routing_rules order by position"))).scalars().all()
    assert names == ["second", "first"]
    with pytest.raises(IntegrityError, match="routing_rules_tenant_id_position_key"):
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            await conn.execute(text(INSERT_RULE), rule(tenant, 1, "duplicate"))


async def test_rule_agent_must_belong_to_the_tenant(rw_engine, two_tenants):
    a, b = two_tenants
    with pytest.raises(IntegrityError, match="routing_rules_tenant_id_agent_id_fkey"):
        async with tenant_tx(rw_engine, a.tenant_id) as conn:
            await conn.execute(text(INSERT_RULE), rule(a, 1, "foreign agent", agent=b.agent_id))
    with pytest.raises(IntegrityError, match="routing_rules_tenant_id_persona_id_fkey"):
        async with tenant_tx(rw_engine, a.tenant_id) as conn:
            await conn.execute(text(INSERT_RULE), rule(a, 1, "foreign persona", persona=b.persona_id))
    async with tenant_tx(rw_engine, a.tenant_id) as conn:
        await conn.execute(text(INSERT_RULE), rule(a, 1, "no persona", persona=None))
        variables = (await conn.execute(text("select variables from app.routing_rules"))).scalar_one()
    assert variables == {}


async def test_second_lookup_integration_is_refused(rw_engine, tenant):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(text(INSERT_INTEGRATION), {"id": new_id(), "t": tenant.tenant_id, "kind": "lookup"})
    with pytest.raises(IntegrityError, match="integrations_one_lookup"):
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            await conn.execute(text(INSERT_INTEGRATION), {"id": new_id(), "t": tenant.tenant_id, "kind": "lookup"})


async def test_lookup_limit_is_per_tenant(rw_engine, two_tenants):
    for rows in two_tenants:
        async with tenant_tx(rw_engine, rows.tenant_id) as conn:
            await conn.execute(text(INSERT_INTEGRATION), {"id": new_id(), "t": rows.tenant_id, "kind": "lookup"})


async def test_webhook_integrations_are_not_limited(rw_engine, tenant):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        for _ in range(2):
            await conn.execute(text(INSERT_INTEGRATION), {"id": new_id(), "t": tenant.tenant_id, "kind": "webhook"})
        await conn.execute(text("update app.integrations set last_auth_alert_at = now()"))
        count = (await conn.execute(text("select count(last_auth_alert_at) from app.integrations"))).scalar_one()
    assert count == 2


@pytest.mark.parametrize(
    ("columns", "constraint"),
    [
        ("key, type, label) values (:id, :t, 'plan', 'phone', 'Plan')", "contact_attributes_type_check"),
        (
            "key, type, label) values (:id, :t, 'plan', 'string', 'Plan'), "
            " (gen_random_uuid(), :t, 'plan', 'date', 'P')",
            "contact_attributes_tenant_id_key_key",
        ),
    ],
)
async def test_attribute_type_and_key_are_checked(rw_engine, tenant, columns, constraint):
    with pytest.raises(IntegrityError, match=constraint):
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            await conn.execute(
                text(f"insert into app.contact_attributes (id, tenant_id, {columns}"),
                {"id": new_id(), "t": tenant.tenant_id},
            )


async def test_attribute_flags_default_to_false(rw_engine, tenant):
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(text(INSERT_ATTRIBUTE), {"id": new_id(), "t": tenant.tenant_id})
        row = (
            await conn.execute(text("select prompt_visible, sensitive, pii, enum_values from app.contact_attributes"))
        ).one()
    assert tuple(row) == (False, False, False, None)


def test_downgrade_drops_tables_index_and_column(pg):
    migrate(pg.settings, to="0009")
    try:
        with psycopg.connect(pg.superuser_dsn) as conn:
            assert conn.execute(NEW_TABLES).fetchall() == []
            assert conn.execute(NEW_COLUMN).fetchone() == (0,)
            assert conn.execute(LOOKUP_INDEX).fetchone() == (0,)
    finally:
        migrate(pg.settings, to="head")
    with psycopg.connect(pg.superuser_dsn) as conn:
        assert conn.execute(NEW_TABLES).fetchall() == [("contact_attributes",), ("routing_rules",)]
        assert conn.execute(NEW_COLUMN).fetchone() == (1,)
        assert conn.execute(LOOKUP_INDEX).fetchone() == (1,)
