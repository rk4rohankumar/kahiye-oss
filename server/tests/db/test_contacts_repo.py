import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest
from factories import TenantRows, insert_call, insert_tenant
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import OperationalError

from kahiye.callee import contacts
from kahiye.callee.contacts import (
    AmbiguousPhone,
    ContactHistory,
    UpsertOutcome,
    UpsertSource,
    contact_by_external_id,
    contacts_for_phone,
    ensure_placeholder,
    history,
    upsert_contact,
    upsert_many,
)
from kahiye.contracts.contacts import ContactAttributeDef, ContactUpsert
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, Contact

PHONE_A = "+919000000021"
PHONE_B = "+919000000022"
DEFS = {
    "plan": ContactAttributeDef(key="plan", type="enum", enum_values=["basic", "plus"], label="Plan"),
    "visits": ContactAttributeDef(key="visits", type="number", label="Visits"),
    "note": ContactAttributeDef(key="note", type="string", label="Note"),
}


@pytest.fixture
async def tenant(rw_engine) -> TenantRows:
    return await insert_tenant(rw_engine, slug="acme")


async def upsert(engine, rows: TenantRows, row: ContactUpsert, *, source: UpsertSource = "api") -> UpsertOutcome:
    async with tenant_tx(engine, rows.tenant_id) as conn:
        return await upsert_contact(conn, rows.tenant_id, row, phone=row.phone, source=source, defs=DEFS)


async def stored(engine, rows: TenantRows, phone: str) -> list[contacts.StoredContact]:
    async with tenant_tx(engine, rows.tenant_id) as conn:
        return await contacts_for_phone(conn, phone)


async def insert_contact(engine, rows: TenantRows, phone: str, **values) -> UUID:
    contact_id = new_id()
    async with tenant_tx(engine, rows.tenant_id) as conn:
        await conn.execute(
            insert(Contact).values(
                {"id": contact_id, "tenant_id": rows.tenant_id, "phone_e164": phone, "source": "csv"} | values
            )
        )
    return contact_id


async def placeholder_with_calls(engine, rows: TenantRows, phone: str, n: int) -> tuple[UUID, list[UUID]]:
    async with tenant_tx(engine, rows.tenant_id) as conn:
        placeholder_id = await ensure_placeholder(conn, rows.tenant_id, phone)
        await conn.execute(
            update(Contact)
            .where(Contact.id == placeholder_id)
            .values(calls_count=n, last_called_at=datetime(2026, 9, 2, tzinfo=UTC), last_outcome="callback")
        )
    calls = [
        await insert_call(engine, rows.tenant_id, direction="inbound", from_e164=phone, contact_id=placeholder_id)
        for _ in range(n)
    ]
    return placeholder_id, calls


async def calls_of(engine, rows: TenantRows, contact_id) -> int:
    async with tenant_tx(engine, rows.tenant_id) as conn:
        return (await conn.execute(select(func.count()).where(Call.contact_id == contact_id))).scalar_one()


async def test_external_id_match_updates_and_moves_phone(rw_engine, tenant):
    first = await upsert(
        rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1", name="Asha", language="hi-IN")
    )
    assert first.action == "inserted"

    moved = await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_B, external_id="c-1", name="Asha Rao"))

    assert moved == UpsertOutcome(first.contact_id, "updated")
    assert await stored(rw_engine, tenant, PHONE_A) == []
    [contact] = await stored(rw_engine, tenant, PHONE_B)
    assert (contact.id, contact.name, contact.language) == (first.contact_id, "Asha Rao", "hi-IN")
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        found = await contact_by_external_id(conn, "c-1")
        assert await contact_by_external_id(conn, "c-2") is None
    assert found is not None and found.phone_e164 == PHONE_B


async def test_null_external_id_contact_on_phone_is_updated(rw_engine, tenant):
    contact_id = await insert_contact(rw_engine, tenant, PHONE_A, name="Old", attributes={"plan": "basic", "visits": 2})

    outcome = await upsert(
        rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-9", attributes={"plan": "plus", "visits": None})
    )

    assert outcome == UpsertOutcome(contact_id, "updated")
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert (contact.external_id, contact.name, contact.source) == ("c-9", "Old", "csv")
    assert contact.attributes == {"plan": "plus"}


async def test_two_null_external_id_contacts_on_phone_reject_ambiguous(rw_engine, tenant):
    await insert_contact(rw_engine, tenant, PHONE_A, name="One")
    await insert_contact(rw_engine, tenant, PHONE_A, name="Two")
    await insert_contact(rw_engine, tenant, PHONE_A, name="Three", external_id="c-3")

    with pytest.raises(AmbiguousPhone):
        await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, name="Who"))

    report = await upsert_many(
        rw_engine, tenant.tenant_id, [(7, ContactUpsert(phone=PHONE_A, name="Who"))], source="api", defs=DEFS
    )
    assert (report.rejected, [(i.row, i.code, i.message) for i in report.issues]) == (
        1,
        [(7, "ambiguous_phone", "ambiguous: supply external_id")],
    )
    assert sorted(c.name or "" for c in await stored(rw_engine, tenant, PHONE_A)) == ["One", "Three", "Two"]


async def test_upload_adopts_placeholder_and_keeps_its_calls(rw_engine, tenant):
    placeholder_id, _ = await placeholder_with_calls(rw_engine, tenant, PHONE_A, 2)

    outcome = await upsert(
        rw_engine,
        tenant,
        ContactUpsert(phone=PHONE_A, external_id="c-1", name="Asha", attributes={"plan": "plus"}),
        source="csv",
    )

    assert outcome == UpsertOutcome(placeholder_id, "adopted")
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert (contact.id, contact.source, contact.external_id, contact.name) == (placeholder_id, "csv", "c-1", "Asha")
    assert contact.attributes == {"plan": "plus"}
    assert await calls_of(rw_engine, tenant, placeholder_id) == 2


async def test_upload_matching_existing_contact_merges_placeholder(rw_engine, tenant):
    contact_id = await insert_contact(
        rw_engine,
        tenant,
        PHONE_B,
        external_id="c-1",
        calls_count=1,
        last_called_at=datetime(2026, 8, 1, tzinfo=UTC),
        last_outcome="resolved",
    )
    placeholder_id, _ = await placeholder_with_calls(rw_engine, tenant, PHONE_A, 2)

    outcome = await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1"), source="csv")

    assert outcome == UpsertOutcome(contact_id, "merged")
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert contact.id == contact_id
    assert await calls_of(rw_engine, tenant, contact_id) == 2
    assert await calls_of(rw_engine, tenant, placeholder_id) == 0
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert await history(conn, contact_id) == ContactHistory(
            calls_count=3, last_called_at=datetime(2026, 9, 2, tzinfo=UTC), last_outcome="callback"
        )
        assert (await conn.execute(select(func.count()).where(Contact.id == placeholder_id))).scalar_one() == 0


async def test_null_external_id_contact_merges_placeholder_on_its_phone(rw_engine, tenant):
    placeholder_id, _ = await placeholder_with_calls(rw_engine, tenant, PHONE_A, 1)
    contact_id = await insert_contact(rw_engine, tenant, PHONE_A, name="Real")

    outcome = await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, name="Real Name"))

    assert outcome == UpsertOutcome(contact_id, "merged")
    assert [c.id for c in await stored(rw_engine, tenant, PHONE_A)] == [contact_id]
    assert await calls_of(rw_engine, tenant, contact_id) == 1
    assert await calls_of(rw_engine, tenant, placeholder_id) == 0


async def test_concurrent_unknown_callers_share_one_placeholder(rw_engine, tenant):
    started = asyncio.Event()

    async def ring() -> UUID:
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            placeholder_id = await ensure_placeholder(conn, tenant.tenant_id, PHONE_A)
            started.set()
            await asyncio.sleep(0.2)
            return placeholder_id

    async def ring_second() -> UUID:
        await started.wait()
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            return await ensure_placeholder(conn, tenant.tenant_id, PHONE_A)

    first, second, third = await asyncio.gather(ring(), ring_second(), ring_second())

    assert first == second == third
    [placeholder] = await stored(rw_engine, tenant, PHONE_A)
    assert (placeholder.id, placeholder.source) == (first, "unknown")


async def test_undeclared_attributes_are_never_stored(rw_engine, tenant):
    outcome = await upsert(
        rw_engine, tenant, ContactUpsert(phone=PHONE_A, attributes={"plan": "plus", "branch": "north", "visits": "x"})
    )
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert contact.attributes == {"plan": "plus"}
    assert outcome.dropped == ["visits"]

    report = await upsert_many(
        rw_engine,
        tenant.tenant_id,
        [(2, ContactUpsert(phone=PHONE_B, attributes={"branch": "south", "visits": "y"}))],
        source="api",
        defs=DEFS,
    )
    assert report.ignored_columns == ["branch"]
    assert [(i.row, i.code, i.field) for i in report.issues] == [(2, "attribute_dropped", "visits")]
    [other] = await stored(rw_engine, tenant, PHONE_B)
    assert other.attributes == {}


async def test_none_attribute_clears_the_stored_key(rw_engine, tenant):
    await upsert(
        rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1", attributes={"plan": "plus", "visits": 4})
    )
    await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1", attributes={"plan": None}))
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert contact.attributes == {"visits": 4}


async def test_omitted_fields_keep_and_explicit_none_clears(rw_engine, tenant):
    await upsert(
        rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1", name="Asha", timezone="Asia/Kolkata")
    )
    await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1", name=None))
    [contact] = await stored(rw_engine, tenant, PHONE_A)
    assert (contact.name, contact.timezone) == (None, "Asia/Kolkata")


async def test_bulk_rows_with_bad_phones_are_rejected(rw_engine, tenant):
    report = await upsert_many(
        rw_engine,
        tenant.tenant_id,
        [(1, ContactUpsert(phone="9.19E+11")), (2, ContactUpsert(phone="90000 00021"))],
        source="api",
        defs=DEFS,
    )
    assert (report.inserted, report.rejected) == (1, 1)
    assert [(i.row, i.code) for i in report.issues] == [(1, "phone_invalid")]
    assert len(await stored(rw_engine, tenant, PHONE_A)) == 1


async def test_batches_commit_independently(rw_engine, tenant, monkeypatch):
    rows = [(n + 2, ContactUpsert(phone=f"+9190{n:08d}", external_id=f"c-{n}")) for n in range(1001)]
    real = contacts.upsert_contact

    async def flaky(conn, tenant_id, row, **kwargs):
        if row.external_id == "c-700":
            raise OperationalError("insert", {}, Exception("connection reset"))
        return await real(conn, tenant_id, row, **kwargs)

    monkeypatch.setattr(contacts, "upsert_contact", flaky)
    report = await upsert_many(rw_engine, tenant.tenant_id, rows, source="csv", defs=DEFS)

    assert (report.inserted, report.updated, report.rejected) == (501, 0, 500)
    assert {i.code for i in report.issues} == {"batch_failed"}
    assert [i.row for i in report.issues] == list(range(502, 1002))
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(func.count()).select_from(Contact))).scalar_one() == 501

    monkeypatch.setattr(contacts, "upsert_contact", real)
    again = await upsert_many(rw_engine, tenant.tenant_id, rows, source="csv", defs=DEFS)
    assert (again.inserted, again.updated, again.rejected) == (500, 501, 0)


async def test_merge_keeps_the_outcome_of_the_newer_call(rw_engine, tenant):
    contact_id = await insert_contact(
        rw_engine,
        tenant,
        PHONE_B,
        external_id="c-1",
        calls_count=4,
        last_called_at=datetime(2026, 10, 1, tzinfo=UTC),
        last_outcome="resolved",
    )
    await placeholder_with_calls(rw_engine, tenant, PHONE_A, 1)

    await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1"))

    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert await history(conn, contact_id) == ContactHistory(
            calls_count=5, last_called_at=datetime(2026, 10, 1, tzinfo=UTC), last_outcome="resolved"
        )


async def test_upsert_waits_for_a_placeholder_in_flight(rw_engine, tenant):
    held = asyncio.Event()

    async def unknown_caller() -> UUID:
        async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
            placeholder_id = await ensure_placeholder(conn, tenant.tenant_id, PHONE_A)
            held.set()
            await asyncio.sleep(0.3)
            return placeholder_id

    async def upload() -> UpsertOutcome:
        await held.wait()
        return await upsert(rw_engine, tenant, ContactUpsert(phone=PHONE_A, external_id="c-1"), source="csv")

    placeholder_id, outcome = await asyncio.gather(unknown_caller(), upload())

    assert outcome == UpsertOutcome(placeholder_id, "adopted")
    assert [c.id for c in await stored(rw_engine, tenant, PHONE_A)] == [placeholder_id]


async def test_concurrent_batches_sharing_phones_in_opposite_order_both_complete(rw_engine, tenant):
    phones = [f"+91900000{n:04d}" for n in range(40)]
    forward = [(n + 2, ContactUpsert(phone=phone, external_id=f"c-{n}")) for n, phone in enumerate(phones)]
    backward = [(41 - n, ContactUpsert(phone=phones[n], external_id=f"c-{n}")) for n in reversed(range(40))]

    reports = await asyncio.gather(
        upsert_many(rw_engine, tenant.tenant_id, forward, source="csv", defs=DEFS),
        upsert_many(rw_engine, tenant.tenant_id, backward, source="api", defs=DEFS),
    )

    assert [(r.inserted + r.updated, r.rejected, r.issues) for r in reports] == [(40, 0, []), (40, 0, [])]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(func.count()).select_from(Contact))).scalar_one() == 40


async def test_a_bad_row_is_a_row_issue_not_a_failed_batch(rw_engine, tenant):
    bad = ContactUpsert.model_construct(phone=PHONE_B, attributes={"note": "nul\x00here"})
    rows = [(2, ContactUpsert(phone=PHONE_A)), (3, bad), (4, ContactUpsert(phone="+919000000023"))]

    report = await upsert_many(rw_engine, tenant.tenant_id, rows, source="api", defs=DEFS)

    assert (report.inserted, report.rejected) == (2, 1)
    assert [(i.row, i.code) for i in report.issues] == [(3, "row_invalid")]
    assert await stored(rw_engine, tenant, PHONE_B) == []


async def test_other_tenants_cannot_see_or_merge_a_placeholder(rw_engine, tenant):
    other = await insert_tenant(rw_engine, slug="globex")
    await insert_contact(rw_engine, tenant, PHONE_B, external_id="c-1")
    placeholder_id, _ = await placeholder_with_calls(rw_engine, tenant, PHONE_A, 2)

    async with tenant_tx(rw_engine, other.tenant_id) as conn:
        assert await contacts_for_phone(conn, PHONE_A) == []
        assert await contact_by_external_id(conn, "c-1") is None
    outcome = await upsert(rw_engine, other, ContactUpsert(phone=PHONE_A, external_id="c-1"))

    assert outcome.action == "inserted"
    assert [c.id for c in await stored(rw_engine, tenant, PHONE_A)] == [placeholder_id]
    assert await calls_of(rw_engine, tenant, placeholder_id) == 2
    assert [c.id for c in await stored(rw_engine, other, PHONE_A)] == [outcome.contact_id]
