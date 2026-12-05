from typing import Annotated

from fastapi import Depends, Header, Response

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import require
from kahiye.api.principal import Caller
from kahiye.contracts import CallAccepted, CallCreate
from kahiye.outbound.intents import Requester, create_call_intent


async def create_call(
    body: CallCreate,
    response: Response,
    deps: Annotated[ApiDeps, Depends(api_deps)],
    caller: Caller,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)],
) -> CallAccepted:
    require(caller, "calls:write")
    kind = caller.actor.kind
    if kind not in ("api_key", "system"):
        raise ApiError(403, "role_insufficient", "calls are placed with an API key")
    result = await create_call_intent(
        deps.db,
        deps.jobs,
        tenant_id=caller.tenant_id,
        body=body,
        idempotency_key=idempotency_key,
        requester=Requester(kind, caller.actor.id),
        now=deps.clock(),
        env=deps.settings.env,
    )
    if not result.created:
        response.status_code = 200
    return result.accepted
