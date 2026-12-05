from uuid import UUID

import procrastinate
import structlog
from sqlalchemy import text

from kahiye.contracts import DeliverJob
from kahiye.jobs import app, defer
from kahiye.jobs.deps import JobDeps
from kahiye.postcall.webhooks import MAX_IN_FLIGHT_PER_ENDPOINT, deliver_once, reclaim_stale

logger = structlog.get_logger()


@app.task(name="deliver", queue="webhooks", pass_context=True)
async def deliver(context: procrastinate.JobContext, delivery_id: str, tenant_id: str) -> None:
    job = DeliverJob(delivery_id=UUID(delivery_id), tenant_id=UUID(tenant_id))
    deps: JobDeps = context.additional_context["deps"]
    await deliver_once(
        deps.db, deps.kms, deps.safe_http, tenant_id=job.tenant_id, delivery_id=job.delivery_id, now=deps.clock()
    )


async def defer_delivery(jobs: procrastinate.App, delivery_id: UUID, tenant_id: UUID, *, queue: str) -> None:
    await defer(
        jobs,
        "deliver",
        queueing_lock=f"deliver:{delivery_id}",
        queue=queue,
        delivery_id=str(delivery_id),
        tenant_id=str(tenant_id),
    )


@app.periodic(cron="* * * * *")
@app.task(name="webhooks_drain", queue="webhooks", pass_context=True)
async def webhooks_drain(context: procrastinate.JobContext, timestamp: int) -> None:
    deps: JobDeps = context.additional_context["deps"]
    now = deps.clock()
    reclaimed = await reclaim_stale(deps.db, now)
    async with deps.db.begin() as conn:
        due = (
            await conn.execute(
                text("select id, tenant_id, queue from platform.due_webhook_deliveries(:now, :cap)"),
                {"now": now, "cap": MAX_IN_FLIGHT_PER_ENDPOINT},
            )
        ).all()
    for row in due:
        await defer_delivery(deps.jobs, row.id, row.tenant_id, queue=row.queue)
    logger.info("webhooks_drained", timestamp=timestamp, deferred=len(due), reclaimed=reclaimed)
