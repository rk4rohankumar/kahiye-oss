from typing import Annotated

from fastapi import APIRouter, Depends, Query

from kahiye.api.calllog import bad_cursor
from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.contracts.opsapi import AuditPage
from kahiye.tenants import calllog


async def list_audit(
    deps: Annotated[ApiDeps, Depends(api_deps)],
    caller: Annotated[Principal, Depends(needs("audit:read"))],
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    action: Annotated[str | None, Query(max_length=100)] = None,
) -> AuditPage:
    try:
        return await calllog.list_audit(deps.db, caller.tenant_id, cursor=cursor, limit=limit, action=action)
    except calllog.BadCursor as err:
        raise bad_cursor() from err


def mount(router: APIRouter) -> None:
    router.add_api_route("/audit", list_audit, methods=["GET"])
