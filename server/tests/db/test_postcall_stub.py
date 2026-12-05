import base64
from collections.abc import AsyncIterator

import psycopg
import pytest
from factories import insert_call, insert_tenant, worker_app
from sqlalchemy import select

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call
from kahiye.core.settings import Settings
from kahiye.jobs.deps import JobDeps, open_job_deps
from kahiye.postcall import defer_postcall, finish_call

KEY = base64.b64encode(bytes(range(32))).decode()


@pytest.fixture
async def worker_deps(pg) -> AsyncIterator[JobDeps]:
    settings = Settings.model_validate(
        {"env": "test", "provider_mode": "fake", "database_url": pg.app_rw_dsn, "dev_kms_key": KEY}
    )
    jobs = worker_app(pg.app_rw_dsn)
    async with jobs.open_async(), open_job_deps(settings, jobs) as deps:
        yield deps


async def run_postcall_worker(deps: JobDeps) -> None:
    await deps.jobs.run_worker_async(
        queues=["postcall"], wait=False, install_signal_handlers=False, additional_context={"deps": deps}
    )


def jobs_by_status(pg) -> list[tuple[str, int]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute("select status, attempts from procrastinate_jobs order by id").fetchall()


async def post_call_status(deps: JobDeps, tenant_id, call_id) -> str | None:
    async with tenant_tx(deps.db, tenant_id) as conn:
        return await conn.scalar(select(Call.post_call_status).where(Call.id == call_id))


async def test_postcall_stub_marks_done_after_the_call_ended_event(pg, worker_deps):
    tenant = await insert_tenant(worker_deps.db, slug="acme")
    call_id = await insert_call(worker_deps.db, tenant.tenant_id, direction="inbound", status="in_progress")
    await finish_call(
        worker_deps.db,
        worker_deps.jobs,
        tenant_id=tenant.tenant_id,
        call_id=call_id,
        ended_reason="goals_met",
        slot_reason="completed",
        source="engine",
    )
    assert await post_call_status(worker_deps, tenant.tenant_id, call_id) == "pending"
    await run_postcall_worker(worker_deps)
    assert await post_call_status(worker_deps, tenant.tenant_id, call_id) == "done"
    assert jobs_by_status(pg) == [("succeeded", 1)]


async def test_postcall_stub_retries_while_the_call_is_live(pg, worker_deps):
    tenant = await insert_tenant(worker_deps.db, slug="acme")
    call_id = await insert_call(worker_deps.db, tenant.tenant_id, direction="inbound", status="in_progress")
    await defer_postcall(worker_deps.jobs, call_id=call_id, tenant_id=tenant.tenant_id)
    await run_postcall_worker(worker_deps)
    assert jobs_by_status(pg) == [("todo", 1)]
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(retry_in,)] = conn.execute("select scheduled_at - now() from procrastinate_jobs").fetchall()
    assert retry_in.total_seconds() > 0
    assert await post_call_status(worker_deps, tenant.tenant_id, call_id) is None


async def test_postcall_stub_rerun_is_harmless(pg, worker_deps):
    tenant = await insert_tenant(worker_deps.db, slug="acme")
    call_id = await insert_call(worker_deps.db, tenant.tenant_id, direction="inbound", status="answering")
    await finish_call(
        worker_deps.db,
        worker_deps.jobs,
        tenant_id=tenant.tenant_id,
        call_id=call_id,
        ended_reason="callee_hangup",
        slot_reason="unclaimed",
        source="hangup_webhook",
    )
    await run_postcall_worker(worker_deps)
    await defer_postcall(worker_deps.jobs, call_id=call_id, tenant_id=tenant.tenant_id)
    await run_postcall_worker(worker_deps)
    assert jobs_by_status(pg) == [("succeeded", 1), ("succeeded", 1)]
    assert await post_call_status(worker_deps, tenant.tenant_id, call_id) == "done"
