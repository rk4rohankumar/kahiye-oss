from hashlib import sha256

import psycopg
import pytest
from factories import (
    PLIVO_AUTH_ID,
    insert_call,
    insert_carrier_account,
    insert_phone_number,
    insert_row,
    insert_tenant,
)
from psycopg.types.json import Jsonb
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from kahiye.core.ids import new_id

SPEC_STATUSES = [
    "queued",
    "blocked",
    "dialing",
    "dialing_unknown",
    "routing",
    "answering",
    "in_progress",
    "ended",
    "not_connected",
    "failed",
    "rejected",
]
SPEC_ENDED_REASONS = [
    "goals_met",
    "callee_request",
    "wrong_number",
    "identity_denied",
    "message_taken",
    "callee_hangup",
    "silence",
    "max_duration",
    "transfer",
    "escalated",
    "opt_out",
    "human_fallback",
    "voicemail",
    "provider_error",
    "engine_crash",
    "lost",
    "carrier_error",
    "capacity",
    "tenant_suspended",
    "no_answer",
    "busy",
    "callee_rejected",
    "failed_to_initiate",
    "compliance_blocked",
    "other",
]
BAD_CALL_VALUES = [
    ("direction", "sideways"),
    ("status", "done"),
    ("ended_reason", "bored"),
    ("requested_by_kind", "robot"),
    ("recording_status", "lost"),
    ("post_call_status", "queued"),
    ("memory_status", "queued"),
    ("webhook_status", "queued"),
]


def call(tenant_id, **columns) -> dict[str, object]:
    return {"id": new_id(), "tenant_id": tenant_id, "direction": "outbound", "status": "queued"} | columns


def insert_account(conn, tenant_id, provider, token_secret_id, auth_id=PLIVO_AUTH_ID) -> None:
    insert_row(
        conn,
        "carrier_accounts",
        id=new_id(),
        tenant_id=tenant_id,
        provider=provider,
        auth_id=auth_id,
        token_secret_id=token_secret_id,
        api_base="https://api.plivo.com",
        pacing_key=auth_id,
    )


async def test_live_e164_unique_across_tenants_and_reusable_after_release(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    first = await insert_phone_number(rw_engine, a.tenant_id, e164="+919000000001")
    with pytest.raises(IntegrityError, match="phone_numbers_live_e164_key"):
        await insert_phone_number(rw_engine, b.tenant_id, e164="+919000000001")
    with psycopg.connect(pg.superuser_dsn) as su:
        su.execute("update app.phone_numbers set released_at = now() where id = %s", (first,))
    await insert_phone_number(rw_engine, b.tenant_id, e164="+919000000001")
    await insert_phone_number(rw_engine, a.tenant_id, e164="+919000000001", released=True)


async def test_resolve_inbound_number_crosses_tenants_and_skips_released_numbers(rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    number_id = await insert_phone_number(rw_engine, a.tenant_id, e164="+919000000001")
    await insert_phone_number(rw_engine, b.tenant_id, e164="+919000000002", released=True)
    carrier_account_id = await insert_carrier_account(rw_engine, a.tenant_id)
    resolve = text("select * from platform.resolve_inbound_number(:e164)")
    async with rw_engine.begin() as conn:
        live = (await conn.execute(resolve, {"e164": "+919000000001"})).all()
        released = (await conn.execute(resolve, {"e164": "+919000000002"})).all()
        unknown = (await conn.execute(resolve, {"e164": "+919000000009"})).all()
    assert [tuple(row) for row in live] == [(a.tenant_id, number_id, carrier_account_id)]
    assert released == [] and unknown == []


@pytest.mark.parametrize(
    "overrides",
    [{"series": "vanity"}, {"purposes": ["service", "marketing"]}, {"purposes": []}, {"inbound_reserve_slots": -1}],
)
async def test_phone_number_checks(pg, rw_engine, overrides):
    a = await insert_tenant(rw_engine, slug="acme")
    carrier_account_id = await insert_carrier_account(rw_engine, a.tenant_id)
    row = {
        "tenant_id": a.tenant_id,
        "e164": "+919000000001",
        "carrier_account_id": carrier_account_id,
        "series": "landline_10d",
        "purposes": ["service"],
        "inbound_reserve_slots": 0,
    }
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        with pytest.raises(psycopg.errors.CheckViolation):
            insert_row(su, "phone_numbers", id=new_id(), **(row | overrides))
        insert_row(su, "phone_numbers", id=new_id(), **row)


async def test_calls_uniques(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    campaign_contact_id = new_id()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        for column, value in (("carrier_call_id", "carrier-1"), ("idempotency_key", "idem-1")):
            insert_row(su, "calls", **call(a.tenant_id, **{column: value}))
            with pytest.raises(psycopg.errors.UniqueViolation, match=f"calls_tenant_id_{column}_key"):
                insert_row(su, "calls", **call(a.tenant_id, **{column: value}))
            insert_row(su, "calls", **call(b.tenant_id, **{column: value}))
        insert_row(su, "calls", **call(a.tenant_id, campaign_contact_id=campaign_contact_id))
        with pytest.raises(psycopg.errors.UniqueViolation, match="calls_campaign_contact_id_attempt_no_key"):
            insert_row(su, "calls", **call(a.tenant_id, campaign_contact_id=campaign_contact_id))
        insert_row(su, "calls", **call(a.tenant_id, campaign_contact_id=campaign_contact_id, attempt_no=2))


async def test_calls_checks(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    call_id = await insert_call(rw_engine, a.tenant_id)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        defaults = su.execute(
            "select recording_status, is_test, attempt_no, drift_flagged, requested_at is not null from app.calls"
            " where id = %s",
            (call_id,),
        ).fetchall()
        assert defaults == [("none", False, 1, False, True)]
        for status in SPEC_STATUSES:
            insert_row(su, "calls", **call(a.tenant_id, status=status))
        for reason in SPEC_ENDED_REASONS:
            insert_row(su, "calls", **call(a.tenant_id, status="ended", ended_reason=reason))
        for column, value in BAD_CALL_VALUES:
            with pytest.raises(psycopg.errors.CheckViolation, match=f"calls_{column}_check"):
                insert_row(su, "calls", **call(a.tenant_id, **{column: value}))


async def test_contacts_single_unknown_placeholder_and_unique_external_id(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    phone = "+919000000001"
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        for source in ("csv", "csv", "unknown"):
            insert_row(su, "contacts", id=new_id(), tenant_id=a.tenant_id, phone_e164=phone, source=source)
        with pytest.raises(psycopg.errors.UniqueViolation, match="contacts_unknown_phone_key"):
            insert_row(su, "contacts", id=new_id(), tenant_id=a.tenant_id, phone_e164=phone, source="unknown")
        insert_row(su, "contacts", id=new_id(), tenant_id=b.tenant_id, phone_e164=phone, source="unknown")
        insert_row(su, "contacts", id=new_id(), tenant_id=a.tenant_id, phone_e164=phone, source="api", external_id="x1")
        with pytest.raises(psycopg.errors.UniqueViolation, match="contacts_external_id_key"):
            insert_row(
                su, "contacts", id=new_id(), tenant_id=a.tenant_id, phone_e164=phone, source="api", external_id="x1"
            )
        insert_row(su, "contacts", id=new_id(), tenant_id=b.tenant_id, phone_e164=phone, source="api", external_id="x1")
        with pytest.raises(psycopg.errors.CheckViolation):
            insert_row(su, "contacts", id=new_id(), tenant_id=a.tenant_id, phone_e164=phone, source="scraped")


async def test_call_turns_and_events_seq_unique_per_call(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    first, second = await insert_call(rw_engine, a.tenant_id), await insert_call(rw_engine, a.tenant_id)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        for table, row in (
            ("call_turns", {"seq": 1, "role": "assistant", "source": "llm", "spoken_text": "Namaste"}),
            ("call_events", {"seq": 1, "type": "node_enter", "payload": Jsonb({"node": "greet"})}),
        ):
            insert_row(su, table, id=new_id(), tenant_id=a.tenant_id, call_id=first, **row)
            with pytest.raises(psycopg.errors.UniqueViolation, match=f"{table}_tenant_id_call_id_seq_key"):
                insert_row(su, table, id=new_id(), tenant_id=a.tenant_id, call_id=first, **row)
            insert_row(su, table, id=new_id(), tenant_id=a.tenant_id, call_id=second, **row)


async def test_dnc_entries_unique_per_tenant_phone_hmac(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    phone_hmac = sha256(b"+919000000001").digest()
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        insert_row(su, "dnc_entries", id=new_id(), tenant_id=a.tenant_id, phone_hmac=phone_hmac, source="manual")
        with pytest.raises(psycopg.errors.UniqueViolation, match="dnc_entries_tenant_id_phone_hmac_key"):
            insert_row(su, "dnc_entries", id=new_id(), tenant_id=a.tenant_id, phone_hmac=phone_hmac, source="api")
        insert_row(su, "dnc_entries", id=new_id(), tenant_id=b.tenant_id, phone_hmac=phone_hmac, source="complaint")
        with pytest.raises(psycopg.errors.CheckViolation):
            insert_row(su, "dnc_entries", id=new_id(), tenant_id=b.tenant_id, phone_hmac=b"\x01", source="rumour")


async def test_calling_policy_purpose_is_checked_and_may_repeat(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    windows = Jsonb([{"days": ["mon"], "start": "09:00", "end": "21:00"}])
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        insert_row(su, "calling_policies", id=new_id(), tenant_id=a.tenant_id, purpose="service", windows=windows)
        insert_row(su, "calling_policies", id=new_id(), tenant_id=a.tenant_id, purpose="service", windows=windows)
        insert_row(su, "calling_policies", id=new_id(), tenant_id=a.tenant_id, purpose="transactional", windows=windows)
        with pytest.raises(psycopg.errors.CheckViolation, match="calling_policies_purpose_check"):
            insert_row(su, "calling_policies", id=new_id(), tenant_id=a.tenant_id, purpose="sales", windows=windows)


async def test_carrier_account_unique_per_tenant_provider_auth_id(pg, rw_engine):
    a = await insert_tenant(rw_engine, slug="acme")
    b = await insert_tenant(rw_engine, slug="globex")
    await insert_carrier_account(rw_engine, a.tenant_id)
    await insert_carrier_account(rw_engine, b.tenant_id)
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as su:
        secrets = dict(su.execute("select tenant_id, id from app.secrets").fetchall())
        with pytest.raises(psycopg.errors.UniqueViolation, match="carrier_accounts_tenant_id_provider_auth_id_key"):
            insert_account(su, a.tenant_id, "plivo", secrets[a.tenant_id])
        insert_account(su, a.tenant_id, "exotel", secrets[a.tenant_id])
        with pytest.raises(psycopg.errors.ForeignKeyViolation, match="carrier_accounts_tenant_id_token_secret_id_fkey"):
            insert_account(su, a.tenant_id, "exotel", secrets[b.tenant_id], auth_id="MAYYYYYYYYYYYYYYYYYY")
