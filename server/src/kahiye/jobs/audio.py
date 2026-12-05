from uuid import UUID

import procrastinate
import structlog

from kahiye.audio import prerender_tenant
from kahiye.audio.fallback import publish_fallback_xml
from kahiye.contracts import FallbackJob, PrerenderJob
from kahiye.jobs import app, defer
from kahiye.jobs.deps import JobDeps

log = structlog.get_logger()


@app.task(
    name="audio.prerender",
    queue="audio",
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=2),
    pass_context=True,
)
async def prerender_job(context: procrastinate.JobContext, tenant_id: str, agent_id: str | None = None) -> None:
    job = PrerenderJob(tenant_id=UUID(tenant_id), agent_id=None if agent_id is None else UUID(agent_id))
    deps: JobDeps = context.additional_context["deps"]
    report = await prerender_tenant(deps.db, deps.storage, deps.speech, job.tenant_id, agent_id=job.agent_id)
    log.info("audio_prerendered", tenant_id=str(job.tenant_id), rendered=report.rendered, skipped=report.skipped)


async def defer_prerender(jobs: procrastinate.App, tenant_id: UUID, *, agent_id: UUID | None = None) -> None:
    if agent_id is None:
        await defer(jobs, "audio.prerender", queueing_lock=f"audio.prerender:{tenant_id}", tenant_id=str(tenant_id))
        return
    lock = f"audio.prerender:{tenant_id}:{agent_id}"
    await defer(jobs, "audio.prerender", queueing_lock=lock, tenant_id=str(tenant_id), agent_id=str(agent_id))


@app.task(
    name="publish_fallback_xml",
    queue="audio",
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=2),
    pass_context=True,
)
async def publish_fallback_job(context: procrastinate.JobContext, tenant_id: str) -> None:
    job = FallbackJob(tenant_id=UUID(tenant_id))
    deps: JobDeps = context.additional_context["deps"]
    digest = await publish_fallback_xml(deps.db, deps.storage, deps.speech, deps.settings, job.tenant_id)
    log.info("fallback_published", tenant_id=str(job.tenant_id), fallback_xml_hash=digest)


async def defer_fallback_publish(jobs: procrastinate.App, tenant_id: UUID) -> None:
    await defer(
        jobs, "publish_fallback_xml", queueing_lock=f"publish_fallback_xml:{tenant_id}", tenant_id=str(tenant_id)
    )
