from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.contracts.common import Direction
from kahiye.contracts.opsapi import CallDetail, CallPage, CallSensitive, RecordingUrl
from kahiye.tenants import calllog

RECORDING_URL_TTL_S = 300

Deps = Annotated[ApiDeps, Depends(api_deps)]
Reader = Annotated[Principal, Depends(needs("calls:read"))]
Sensitive = Annotated[Principal, Depends(needs("calls:sensitive"))]


def not_found() -> ApiError:
    return ApiError(404, "not_found", "no such call")


def bad_cursor() -> ApiError:
    detail = [{"loc": ["query", "cursor"], "msg": "the cursor is not valid", "type": "invalid_cursor"}]
    return ApiError(422, "validation_failed", "the request is invalid", detail)


async def list_calls(
    deps: Deps,
    caller: Reader,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    direction: Direction | None = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
) -> CallPage:
    try:
        return await calllog.list_calls(
            deps.db, caller.tenant_id, cursor=cursor, limit=limit, direction=direction, status=status
        )
    except calllog.BadCursor as err:
        raise bad_cursor() from err


async def get_call(call_id: UUID, deps: Deps, caller: Reader) -> CallDetail:
    try:
        return await calllog.call_detail(deps.db, caller.tenant_id, call_id)
    except calllog.UnknownCall as err:
        raise not_found() from err


async def get_sensitive(call_id: UUID, deps: Deps, caller: Sensitive) -> CallSensitive:
    try:
        return await calllog.call_sensitive(deps.db, caller.tenant_id, call_id, caller.actor)
    except calllog.UnknownCall as err:
        raise not_found() from err


async def mint_recording_url(call_id: UUID, deps: Deps, caller: Sensitive) -> RecordingUrl:
    try:
        key = await calllog.recording_key(deps.db, caller.tenant_id, call_id, caller.actor, RECORDING_URL_TTL_S)
    except calllog.UnknownCall as err:
        raise not_found() from err
    except calllog.NoRecording as err:
        raise ApiError(404, "no_recording", "this call has no recording available") from err
    url = deps.storage.presign_get("recordings", key, expires_s=RECORDING_URL_TTL_S)
    return RecordingUrl(url=url, expires_at=deps.clock() + timedelta(seconds=RECORDING_URL_TTL_S))


def mount(router: APIRouter) -> None:
    router.add_api_route("/calls", list_calls, methods=["GET"])
    router.add_api_route("/calls/{call_id}", get_call, methods=["GET"])
    router.add_api_route("/calls/{call_id}/sensitive", get_sensitive, methods=["GET"])
    router.add_api_route("/calls/{call_id}/recording-url", mint_recording_url, methods=["POST"])
