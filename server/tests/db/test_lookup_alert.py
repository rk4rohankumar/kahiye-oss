from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import httpx
import psycopg
import pytest
from engine_harness import engine_settings, job_deps
from factories import insert_membership, insert_user, worker_app
from sqlalchemy import insert, select, update

from kahiye.core.db import tenant_tx
from kahiye.core.email import Email
from kahiye.core.ids import new_id
from kahiye.core.models.integrations import Integration
from kahiye.jobs.alerts import defer_lookup_auth_alert
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

LOOKUP_URL = "https://lookup.example.test/kahiye"


class Outbox:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    def send(self, email: Email) -> None:
        self.sent.append(email)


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


async def lookup_integration(rw_engine, tenant_id: UUID) -> UUID:
    integration_id = new_id()
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            insert(Integration).values(
                id=integration_id, tenant_id=tenant_id, kind="lookup", url=LOOKUP_URL, enabled=False
            )
        )
    return integration_id


async def member(rw_engine, auth_engine, tenant_id: UUID, email: str, role: str, status: str = "active") -> None:
    await insert_membership(rw_engine, tenant_id, await insert_user(auth_engine, email=email, status=status), role)


def alert_jobs(pg) -> list[tuple[str, str]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(
            "select queue_name, status from procrastinate_jobs where task_name = 'lookup_auth_alert' order by id"
        ).fetchall()


async def run_alerts(pg, rw_engine, outbox: Outbox, tenant_id: UUID, integration_id: UUID) -> None:
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async(), httpx.AsyncClient() as http:
        deps = replace(
            job_deps(engine_settings(pg), rw_engine, clock=lambda: datetime.now(UTC), http=http, jobs=jobs),
            email=outbox,
        )
        await defer_lookup_auth_alert(jobs, tenant_id, integration_id)
        await jobs.run_worker_async(
            queues=["default"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
        )


async def test_auth_alert_emails_admins_once_per_hour(pg, rw_engine, auth_engine, tenant):
    tenant_id = tenant.tenant_id
    integration_id = await lookup_integration(rw_engine, tenant_id)
    await member(rw_engine, auth_engine, tenant_id, "owner@example.test", "owner")
    await member(rw_engine, auth_engine, tenant_id, "admin@example.test", "admin")
    await member(rw_engine, auth_engine, tenant_id, "editor@example.test", "editor")
    await member(rw_engine, auth_engine, tenant_id, "gone@example.test", "admin", status="disabled")
    other = await create_tenant(
        rw_engine,
        slug="other",
        legal_name="Other Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(),
    )
    await member(rw_engine, auth_engine, other.tenant_id, "other-owner@example.test", "owner")
    await member(rw_engine, auth_engine, other.tenant_id, "other-admin@example.test", "admin")
    outbox = Outbox()

    await run_alerts(pg, rw_engine, outbox, tenant_id, integration_id)
    await run_alerts(pg, rw_engine, outbox, tenant_id, integration_id)

    assert sorted(email.to for email in outbox.sent) == ["admin@example.test", "owner@example.test"]
    assert alert_jobs(pg) == [("default", "succeeded"), ("default", "succeeded")]
    email = outbox.sent[0]
    assert "lookup" in email.subject.lower()
    assert "lookup.example.test" in email.text and "+91" not in email.text
    async with tenant_tx(rw_engine, tenant_id) as conn:
        alerted = await conn.scalar(select(Integration.last_auth_alert_at).where(Integration.id == integration_id))
    assert alerted is not None


async def test_auth_alert_repeats_after_an_hour(pg, rw_engine, auth_engine, tenant):
    tenant_id = tenant.tenant_id
    integration_id = await lookup_integration(rw_engine, tenant_id)
    await member(rw_engine, auth_engine, tenant_id, "owner@example.test", "owner")
    outbox = Outbox()
    await run_alerts(pg, rw_engine, outbox, tenant_id, integration_id)
    async with tenant_tx(rw_engine, tenant_id) as conn:
        await conn.execute(
            update(Integration)
            .where(Integration.id == integration_id)
            .values(last_auth_alert_at=datetime(2026, 1, 1, tzinfo=UTC))
        )
    await run_alerts(pg, rw_engine, outbox, tenant_id, integration_id)
    assert [email.to for email in outbox.sent] == ["owner@example.test", "owner@example.test"]
