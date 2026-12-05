from uuid import UUID

import procrastinate
import structlog

from kahiye.contracts import DialJob
from kahiye.jobs import app
from kahiye.jobs.deps import JobDeps
from kahiye.outbound import dial as outbound
from kahiye.telephony.plivo.adapter import PlivoAdapter

logger = structlog.get_logger()


@app.task(name="dial", queue="dialer", pass_context=True)
async def dial(context: procrastinate.JobContext, call_id: str, tenant_id: str) -> None:
    job = DialJob(call_id=UUID(call_id), tenant_id=UUID(tenant_id))
    deps: JobDeps = context.additional_context["deps"]
    result = await outbound.dial_call(deps, PlivoAdapter(deps.http), call_id=job.call_id, tenant_id=job.tenant_id)
    logger.info("dial_finished", call_id=call_id, tenant_id=tenant_id, result=result)
