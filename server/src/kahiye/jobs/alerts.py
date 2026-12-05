from urllib.parse import urlsplit
from uuid import UUID

import procrastinate
import structlog
from sqlalchemy import text

from kahiye.core.db import tenant_tx
from kahiye.core.email import deliver
from kahiye.emails import render_email, settings_link
from kahiye.jobs import app, defer
from kahiye.jobs.deps import JobDeps

logger = structlog.get_logger()

CLAIM_ALERT = text(
    "UPDATE app.integrations SET last_auth_alert_at = now()"
    " WHERE id = :id AND (last_auth_alert_at IS NULL OR last_auth_alert_at < now() - interval '1 hour')"
    " RETURNING url"
)
ADMIN_EMAILS = text(
    "SELECT u.email FROM app.memberships m JOIN app.users u ON u.id = m.user_id"
    " WHERE m.tenant_id = :tenant_id AND m.role IN ('owner', 'admin') AND u.status = 'active' ORDER BY u.email"
)


async def send_lookup_auth_alert(deps: JobDeps, tenant_id: UUID, integration_id: UUID) -> int:
    """Emails the tenant's owners and admins at most once an hour per integration; returns the emails sent."""
    async with tenant_tx(deps.db, tenant_id) as conn:
        url = await conn.scalar(CLAIM_ALERT, {"id": integration_id})
        if url is None:
            return 0
        recipients = list(await conn.scalars(ADMIN_EMAILS, {"tenant_id": tenant_id}))
    host = urlsplit(url).hostname or "your lookup URL"
    link = settings_link(deps.settings)
    sent = 0
    for to in recipients:
        sent += await deliver(deps.email, render_email("lookup_auth_failed", to, host=host, link=link))
    logger.info("lookup_auth_alert", integration_id=str(integration_id), recipients=len(recipients), sent=sent)
    return sent


@app.task(name="lookup_auth_alert", queue="default", pass_context=True)
async def lookup_auth_alert(context: procrastinate.JobContext, tenant_id: str, integration_id: str) -> None:
    deps: JobDeps = context.additional_context["deps"]
    await send_lookup_auth_alert(deps, UUID(tenant_id), UUID(integration_id))


async def defer_lookup_auth_alert(jobs: procrastinate.App, tenant_id: UUID, integration_id: UUID) -> None:
    await defer(
        jobs,
        "lookup_auth_alert",
        queueing_lock=f"lookup_auth_alert:{integration_id}",
        tenant_id=str(tenant_id),
        integration_id=str(integration_id),
    )
