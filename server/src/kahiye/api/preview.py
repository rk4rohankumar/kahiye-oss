from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.api.configs import Deps, Writer, mapped
from kahiye.api.errors import ApiError
from kahiye.callsetup import PrepareRefused, prepare_call
from kahiye.contracts import CallRequest, CallSetupInputs, PreparedCall, PreviewRequest, PreviewResponse
from kahiye.core.audit import write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.telephony import PhoneNumber
from kahiye.tenants import configs

PREVIEW_LOOKUP_BUDGET_MS = 5000


async def number_e164(db: AsyncEngine, tenant_id: UUID, number_id: UUID) -> str:
    async with tenant_tx(db, tenant_id) as conn:
        e164 = await conn.scalar(select(PhoneNumber.e164).where(PhoneNumber.id == number_id))
    if e164 is None:
        error = {"loc": ["body", "phone_number_id"], "msg": "no such number", "type": "not_found"}
        raise ApiError(422, "validation_failed", "the number does not exist", [error])
    return e164


def surfaced_contacts(prepared: PreparedCall) -> dict[str, object] | None:
    """What a preview showed of callee data: the callee phone and the stored contact ids, or None if nothing."""
    callee = prepared.callee
    ids = [str(i) for i in (callee.contact_id, *(c.contact_id for c in callee.candidates)) if i is not None]
    looked_up = prepared.decision.lookup is not None and prepared.decision.lookup.outcome != "not_configured"
    if not ids and not looked_up and callee.source == "none":
        return None
    return {"phone": callee.phone, "contact_ids": list(dict.fromkeys(ids)), "lookup": looked_up}


async def preview_call(body: PreviewRequest, deps: Deps, caller: Writer) -> PreviewResponse:
    async with mapped():
        revision = await configs.draft_revision(deps.db, caller.tenant_id, body.agent) if body.draft else None
    from_e164, to_e164 = body.from_e164, body.to_e164
    # The simulator sends the number and the other party; a missing number side comes from the number (A52).
    if body.phone_number_id is not None and body.direction == "inbound" and to_e164 is None:
        to_e164 = await number_e164(deps.db, caller.tenant_id, body.phone_number_id)
    if body.phone_number_id is not None and body.direction == "outbound" and from_e164 is None:
        from_e164 = await number_e164(deps.db, caller.tenant_id, body.phone_number_id)
    try:
        inputs = CallSetupInputs(
            tenant_id=caller.tenant_id,
            direction=body.direction,
            phone_number_id=body.phone_number_id,
            from_e164=from_e164,
            to_e164=to_e164,
            call_id=new_id(),
            request=CallRequest(source="api", agent=body.agent, persona=body.persona, variables=body.variables),
            agent_draft_revision=revision,
            callee_fixture=body.callee,
            now=body.at or deps.clock(),
            lookup_budget_ms=PREVIEW_LOOKUP_BUDGET_MS,
            retries=0,
        )
        # Unticked, the trace says not_configured and warns lookup_skipped_in_preview (Ruling 5).
        # Stored contacts and the tenant lookup are callee data: without contacts:read the preview skips both
        # (warning contacts_skipped_in_preview); with it, what was shown is audited as contacts.previewed (§12.1).
        reads = "contacts:read" in caller.permissions
        lookup = deps.lookup if body.live_lookup and reads else None
        prepared = await prepare_call(
            deps.db, inputs, env=deps.settings.env, dry_run=True, lookup=lookup, contacts=reads
        )
    except ValidationError as err:
        errors = [{"loc": ["body", *e["loc"]], "msg": e["msg"], "type": e["type"]} for e in err.errors()]
        raise ApiError(422, "validation_failed", "the request is invalid", errors) from err
    except PrepareRefused as err:
        raise ApiError(422, "validation_failed", str(err)) from err
    if reads and body.callee is None and (shown := surfaced_contacts(prepared)) is not None:
        async with tenant_tx(deps.db, caller.tenant_id) as conn:
            await write_audit(conn, caller.tenant_id, caller.actor, "contacts.previewed", "contact", None, after=shown)
    return PreviewResponse(
        routing_trace=prepared.decision,
        compiled=prepared.compiled,
        config_hash=prepared.config_hash,
        warnings=prepared.decision.warnings,
    )
