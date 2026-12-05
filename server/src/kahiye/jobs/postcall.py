from uuid import UUID

import procrastinate
from sqlalchemy import exists, select, update

from kahiye.contracts import PostCallJob
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent
from kahiye.jobs import app
from kahiye.jobs.deps import JobDeps


class PostCallNotReady(Exception):
    pass


@app.task(
    name="postcall",
    queue="postcall",
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=2),
    pass_context=True,
)
async def postcall(context: procrastinate.JobContext, call_id: str, tenant_id: str) -> None:
    job = PostCallJob(call_id=UUID(call_id), tenant_id=UUID(tenant_id))
    deps: JobDeps = context.additional_context["deps"]
    async with tenant_tx(deps.db, job.tenant_id) as conn:
        status = await conn.scalar(select(Call.status).where(Call.id == job.call_id))
        ended = exists().where(CallEvent.call_id == job.call_id, CallEvent.type == "call_ended")
        if status != "ended" or not await conn.scalar(select(ended)):
            raise PostCallNotReady(f"call {job.call_id} is {status}; its call_ended event is not flushed yet")
        await conn.execute(
            update(Call)
            .where(Call.id == job.call_id, Call.post_call_status.in_(("pending", "running")))
            .values(post_call_status="done")
        )
