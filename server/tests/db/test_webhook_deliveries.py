import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
import respx
from factories import insert_call, minio_fields, worker_app
from sqlalchemy import insert, select, text

import kahiye.core.safe_http as safe_http_module
import kahiye.jobs.audio
from kahiye.audio import PrerenderReport
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms
from kahiye.core.models.integrations import WebhookDelivery
from kahiye.core.models.runtime import CallEvent
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.signing import verify
from kahiye.jobs import defer
from kahiye.jobs.audio import defer_prerender
from kahiye.jobs.deps import open_job_deps
from kahiye.jobs.webhooks import defer_delivery
from kahiye.jobs.worker import run_worker
from kahiye.postcall.webhooks import RETRY_SCHEDULE_S, create_event, deliver_once
from kahiye.tenants.integrations import create_webhook_integration, rotate_webhook_secret
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

KEY = base64.b64encode(bytes(range(32))).decode()
KMS = LocalKms(bytes(range(32)))
URL = "https://hooks.example.test/kahiye"
POISON_URL = "https://poison.example.test/kahiye"
TARGET = "https://203.0.113.10:443/kahiye"
POISON = "https://203.0.113.11:443/kahiye"
NOW = datetime(2026, 10, 10, 10, 0, tzinfo=UTC)
ESCALATION = {
    "source": "phrase",
    "reason": None,
    "phrase": "emergency",
    "target": "Urgent line",
    "outcome": "connected",
}
REQUEST_ID = re.compile(r"^req_[0-9a-f]{20}$")


async def resolve(host: str, port: int) -> list[str]:
    return ["203.0.113.11" if host.startswith("poison") else "203.0.113.10"]


@pytest.fixture
async def tenant(rw_engine) -> TenantIds:
    return await create_tenant(
        rw_engine,
        slug="acme",
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(),
    )


@pytest.fixture
async def http() -> AsyncIterator[SafeHttp]:
    async with httpx.AsyncClient() as client:
        yield SafeHttp(client, resolver=resolve)


@pytest.fixture
def settings(pg, minio) -> Settings:
    fields = {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    return Settings.model_validate(fields | minio_fields(minio))


async def escalated_call(rw_engine, tenant: TenantIds, *, is_test: bool = False, seq: int = 3) -> UUID:
    call_id = await insert_call(rw_engine, tenant.tenant_id, direction="inbound", status="in_progress", is_test=is_test)
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        await conn.execute(
            insert(CallEvent).values(
                id=new_id(), tenant_id=tenant.tenant_id, call_id=call_id, seq=seq, type="escalation", payload=ESCALATION
            )
        )
    return call_id


async def event(rw_engine, tenant: TenantIds, call_id: UUID, *, is_test: bool = False, seq: int = 3) -> list[UUID]:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        return await create_event(
            conn,
            tenant_id=tenant.tenant_id,
            event_type="call.escalated",
            payload_ref={"call_id": str(call_id), "event_seq": seq},
            queue="urgent",
            is_test=is_test,
        )


async def row(rw_engine, tenant: TenantIds, delivery_id: UUID) -> Any:
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        return (await conn.execute(select(WebhookDelivery).where(WebhookDelivery.id == delivery_id))).one()


async def deliver(rw_engine, tenant: TenantIds, http: SafeHttp, delivery_id: UUID, now: datetime = NOW) -> str:
    return await deliver_once(rw_engine, KMS, http, tenant_id=tenant.tenant_id, delivery_id=delivery_id, now=now)


def deliver_jobs(pg) -> list[tuple[str, str, str]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select queue_name, args->>'delivery_id', status from procrastinate_jobs where task_name = 'deliver'"
            " order by id"
        ).fetchall()


async def test_create_event_inserts_one_row_per_subscribed_endpoint(pg, rw_engine, tenant):
    first, _ = await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    second, _ = await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.failed"])
    disabled, _ = await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute("update app.integrations set enabled = false where id = %s", (disabled,))
        conn.execute(
            "insert into app.integrations (id, tenant_id, kind, url, events) values (%s, %s, 'lookup', %s, %s)",
            (new_id(), tenant.tenant_id, URL, ["call.escalated"]),
        )
    call_id = await escalated_call(rw_engine, tenant)
    ids = await event(rw_engine, tenant, call_id)
    rows = [await row(rw_engine, tenant, delivery_id) for delivery_id in ids]
    assert sorted(r.integration_id for r in rows) == sorted([first, second])
    assert len({r.event_id for r in rows}) == 1 and re.fullmatch(r"evt_[0-9a-f]{20}", rows[0].event_id)
    assert {(r.queue, r.status, r.attempt, r.event_type) for r in rows} == {("urgent", "pending", 0, "call.escalated")}
    assert {json.dumps(r.payload_ref, sort_keys=True) for r in rows} == {
        json.dumps({"call_id": str(call_id), "event_seq": 3}, sort_keys=True)
    }


async def test_test_calls_send_no_webhooks(rw_engine, tenant):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    call_id = await escalated_call(rw_engine, tenant, is_test=True)
    assert await event(rw_engine, tenant, call_id, is_test=True) == []
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        assert (await conn.execute(select(WebhookDelivery))).all() == []


async def test_deliver_signs_and_marks_delivered(rw_engine, tenant, http):
    _, secret = await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    call_id = await escalated_call(rw_engine, tenant)
    [delivery_id] = await event(rw_engine, tenant, call_id)
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(204)
        assert await deliver(rw_engine, tenant, http, delivery_id) == "delivered"
    request, delivered = route.calls.last.request, await row(rw_engine, tenant, delivery_id)
    body = json.loads(request.content)
    assert verify(request.headers["X-Kahiye-Signature"], request.content, secret, now=int(NOW.timestamp()))
    assert request.headers["X-Kahiye-Signature"].startswith(f"t={int(NOW.timestamp())},v1=")
    assert (request.headers["X-Kahiye-Event-Id"], request.headers["Content-Type"]) == (
        delivered.event_id,
        "application/json",
    )
    assert REQUEST_ID.match(request.headers["X-Kahiye-Request-Id"])
    assert (request.headers["Host"], request.extensions["sni_hostname"]) == ("hooks.example.test", "hooks.example.test")
    assert body == {
        "id": delivered.event_id,
        "type": "call.escalated",
        "version": "2026-10-01",
        "occurred_at": body["occurred_at"],
        "tenant_id": str(tenant.tenant_id),
        "data": {
            "call_id": str(call_id),
            "contact": None,
            "source": "phrase",
            "reason": None,
            "phrase": "emergency",
            "target_label": "Urgent line",
            "transfer_status": "connected",
        },
    }
    assert (delivered.status, delivered.attempt, delivered.last_status_code, delivered.last_error) == (
        "delivered",
        1,
        204,
        None,
    )
    assert await deliver(rw_engine, tenant, http, delivery_id) == "delivered"


async def test_rotation_signs_with_both_secrets(rw_engine, tenant, http):
    integration_id, old = await create_webhook_integration(
        rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"]
    )
    new = await rotate_webhook_secret(rw_engine, KMS, tenant.tenant_id, integration_id)
    newest = await rotate_webhook_secret(rw_engine, KMS, tenant.tenant_id, integration_id)
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(200)
        await deliver(rw_engine, tenant, http, delivery_id)
    request, now = route.calls.last.request, int(NOW.timestamp())
    header = request.headers["X-Kahiye-Signature"]
    assert header.count("v1=") == 2
    assert [verify(header, request.content, s, now=now) for s in (newest, new, old)] == [True, True, False]
    async with tenant_tx(rw_engine, tenant.tenant_id) as conn:
        names = (await conn.execute(text("select count(*) from app.secrets where purpose = 'webhook'"))).scalar_one()
    assert names == 2


async def test_event_id_is_stable_across_retries_and_request_id_is_not(rw_engine, tenant, http):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))
    with respx.mock() as mock:
        route = mock.post(TARGET)
        route.side_effect = [httpx.Response(500, text="overloaded"), httpx.Response(200)]
        assert await deliver(rw_engine, tenant, http, delivery_id) == "pending"
        assert await deliver(rw_engine, tenant, http, delivery_id, NOW + timedelta(minutes=1)) == "delivered"
    first, second = (call.request for call in route.calls)
    assert first.headers["X-Kahiye-Event-Id"] == second.headers["X-Kahiye-Event-Id"]
    assert first.headers["X-Kahiye-Request-Id"] != second.headers["X-Kahiye-Request-Id"]
    assert first.content == second.content
    assert (await row(rw_engine, tenant, delivery_id)).attempt == 2


async def test_failure_schedules_the_next_attempt_and_the_last_marks_failed(rw_engine, tenant, http):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))
    now, seen = NOW, []
    with respx.mock() as mock:
        mock.post(TARGET).respond(500, text="overloaded\n<html>trace</html>")
        for _ in RETRY_SCHEDULE_S:
            assert await deliver(rw_engine, tenant, http, delivery_id, now) == "pending"
            pending = await row(rw_engine, tenant, delivery_id)
            seen.append((pending.next_attempt_at - now).total_seconds())
            now = pending.next_attempt_at
        assert await deliver(rw_engine, tenant, http, delivery_id, now) == "failed"
    failed = await row(rw_engine, tenant, delivery_id)
    assert seen == [float(s) for s in RETRY_SCHEDULE_S] and sum(seen) / 3600 == pytest.approx(21.8, abs=0.05)
    assert (failed.status, failed.attempt, failed.last_status_code, failed.last_error) == (
        "failed",
        11,
        500,
        "HTTP 500: overloaded",
    )
    assert await deliver(rw_engine, tenant, http, delivery_id, now) == "failed"


async def test_an_unsafe_endpoint_is_a_failed_attempt(rw_engine, tenant):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))

    async def metadata(host: str, port: int) -> list[str]:
        return ["169.254.169.254"]

    async with httpx.AsyncClient() as client:
        status = await deliver(rw_engine, tenant, SafeHttp(client, resolver=metadata), delivery_id)
    pending = await row(rw_engine, tenant, delivery_id)
    assert (status, pending.last_status_code, pending.last_error) == (
        "pending",
        None,
        "UnsafeUrl: hooks.example.test resolves to a blocked address 169.254.169.254",
    )


async def drain_and_deliver(pg, settings: Settings, queues: list[str], monkeypatch, now: datetime) -> None:
    monkeypatch.setattr(safe_http_module, "resolve", resolve)
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async(), open_job_deps(settings, jobs) as deps:
        await defer(jobs, "webhooks_drain", queueing_lock="webhooks_drain", timestamp=0)
        await jobs.run_worker_async(
            queues=queues,
            wait=False,
            install_signal_handlers=False,
            additional_context={"deps": replace(deps, clock=lambda: now)},
        )


async def test_failed_delivery_is_retried_from_its_row_by_the_drain(pg, rw_engine, tenant, http, settings, monkeypatch):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(TARGET)
        route.side_effect = [httpx.Response(503), httpx.Response(200)]
        assert await deliver(rw_engine, tenant, http, delivery_id) == "pending"
        await drain_and_deliver(pg, settings, ["webhooks", "urgent"], monkeypatch, NOW + timedelta(seconds=30))
        assert (await row(rw_engine, tenant, delivery_id)).status == "pending"
        await drain_and_deliver(pg, settings, ["webhooks", "urgent"], monkeypatch, NOW + timedelta(seconds=61))
    delivered = await row(rw_engine, tenant, delivery_id)
    assert (delivered.status, delivered.attempt, route.call_count) == ("delivered", 2, 2)
    assert deliver_jobs(pg) == [("urgent", str(delivery_id), "succeeded")]


async def test_a_delivery_stuck_delivering_is_reclaimed_by_the_drain(
    pg, rw_engine, tenant, http, settings, monkeypatch
):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [stuck, last] = [(await event(rw_engine, tenant, await escalated_call(rw_engine, tenant)))[0] for _ in range(2)]
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute(
            "update app.webhook_deliveries set status = 'delivering', updated_at = %s where id = %s",
            (NOW - timedelta(minutes=2), stuck),
        )
        conn.execute(
            "update app.webhook_deliveries set status = 'delivering', attempt = %s, updated_at = %s where id = %s",
            (len(RETRY_SCHEDULE_S), NOW - timedelta(minutes=2), last),
        )
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(TARGET).respond(204)
        await drain_and_deliver(pg, settings, ["webhooks", "urgent"], monkeypatch, NOW)
    reclaimed, failed = await row(rw_engine, tenant, stuck), await row(rw_engine, tenant, last)
    assert (reclaimed.status, reclaimed.attempt, route.call_count) == ("delivered", 2, 1)
    assert (failed.status, failed.attempt, failed.last_error) == (
        "failed",
        len(RETRY_SCHEDULE_S) + 1,
        "stale delivering",
    )
    assert deliver_jobs(pg) == [("urgent", str(stuck), "succeeded")]


async def test_drain_caps_two_in_flight_per_endpoint(pg, rw_engine, tenant, settings, monkeypatch):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    ids = [(await event(rw_engine, tenant, await escalated_call(rw_engine, tenant)))[0] for _ in range(4)]
    with psycopg.connect(pg.superuser_dsn) as conn:
        conn.execute("update app.webhook_deliveries set status = 'delivering' where id = %s", (ids[0],))
        for minutes, delivery_id in zip((3, 2, 1), ids[1:], strict=True):
            conn.execute(
                "update app.webhook_deliveries set next_attempt_at = %s where id = %s",
                (NOW - timedelta(minutes=minutes), delivery_id),
            )
    await drain_and_deliver(pg, settings, ["webhooks"], monkeypatch, NOW)
    assert deliver_jobs(pg) == [("urgent", str(ids[1]), "todo")]


async def test_poison_delivery_does_not_block_a_later_event(pg, rw_engine, tenant, settings, monkeypatch):
    urls = {}
    for url in (POISON_URL, URL):
        integration_id, _ = await create_webhook_integration(
            rw_engine, KMS, tenant.tenant_id, url=url, events=["call.escalated"]
        )
        urls[integration_id] = url
    events = [await event(rw_engine, tenant, await escalated_call(rw_engine, tenant)) for _ in range(2)]
    jobs = worker_app(pg.app_rw_dsn)
    with respx.mock(assert_all_called=False) as mock:
        poison = mock.post(POISON).respond(500, text="always broken")
        good = mock.post(TARGET).respond(200)
        monkeypatch.setattr(safe_http_module, "resolve", resolve)
        async with jobs.open_async(), open_job_deps(settings, jobs) as deps:
            for delivery_id in (d for pair in events for d in pair):
                await defer_delivery(jobs, delivery_id, tenant.tenant_id, queue="urgent")
            await jobs.run_worker_async(
                queues=["urgent"],
                wait=False,
                install_signal_handlers=False,
                additional_context={"deps": replace(deps, clock=lambda: NOW)},
            )
    rows = [await row(rw_engine, tenant, d) for pair in events for d in pair]
    assert (poison.call_count, good.call_count) == (2, 2)
    assert sorted((urls[r.integration_id], r.status, r.attempt) for r in rows) == [
        (URL, "delivered", 1),
        (URL, "delivered", 1),
        (POISON_URL, "pending", 1),
        (POISON_URL, "pending", 1),
    ]


async def test_urgent_runs_in_its_own_worker_loop(pg, rw_engine, tenant, settings, monkeypatch):
    released, started = asyncio.Event(), asyncio.Event()

    async def blocked_prerender(*args: Any, **kwargs: Any) -> Any:
        started.set()
        await released.wait()
        return PrerenderReport(rendered=0, skipped=0)

    monkeypatch.setattr(kahiye.jobs.audio, "prerender_tenant", blocked_prerender)
    monkeypatch.setattr(safe_http_module, "resolve", resolve)
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async():
        await defer_prerender(jobs, tenant.tenant_id)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(TARGET).respond(200)
        worker = asyncio.create_task(run_worker(settings))
        try:
            await asyncio.wait_for(started.wait(), 10)
            async with jobs.open_async():
                await defer_delivery(jobs, delivery_id, tenant.tenant_id, queue="urgent")
            for _ in range(200):
                if (await row(rw_engine, tenant, delivery_id)).status == "delivered":
                    break
                await asyncio.sleep(0.05)
            assert (await row(rw_engine, tenant, delivery_id)).status == "delivered"
            assert not released.is_set()
        finally:
            released.set()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def test_a_late_result_does_not_overwrite_a_reclaimed_delivery(pg, rw_engine, tenant, http):
    await create_webhook_integration(rw_engine, KMS, tenant.tenant_id, url=URL, events=["call.escalated"])
    [delivery_id] = await event(rw_engine, tenant, await escalated_call(rw_engine, tenant))

    def reclaimed_while_in_flight(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(pg.superuser_dsn) as conn:
            conn.execute(
                "update app.webhook_deliveries set status = 'pending', attempt = attempt + 1,"
                " last_error = 'stale delivering' where id = %s",
                (delivery_id,),
            )
        return httpx.Response(204)

    with respx.mock() as mock:
        mock.post(TARGET).mock(side_effect=reclaimed_while_in_flight)
        assert await deliver(rw_engine, tenant, http, delivery_id) == "pending"
    late = await row(rw_engine, tenant, delivery_id)
    assert (late.status, late.attempt, late.last_error) == ("pending", 1, "stale delivering")
