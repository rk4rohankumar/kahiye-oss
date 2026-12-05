from typing import Annotated

from fastapi import Depends, Response

from kahiye.api.auth_routes import enforce
from kahiye.api.configs import Deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.auth import throttle
from kahiye.contracts import TestCallCreate, TestCallStarted
from kahiye.postcall import defer_postcall
from kahiye.tenants.browser_calls import BrowserCallError, NoCapacity, start_browser_call

Tester = Annotated[Principal, Depends(needs("calls:test"))]
RETRY_AFTER_S = "5"


def starts_key(caller: Principal) -> str:
    assert caller.actor.id is not None
    if caller.actor.kind == "api_key":
        return throttle.test_call_api_key_key(caller.actor.id)
    return throttle.test_call_user_key(caller.actor.id)


async def create_test_call(body: TestCallCreate, deps: Deps, caller: Tester, response: Response) -> TestCallStarted:
    await enforce(deps, starts_key(caller), throttle.TEST_CALL_REQUESTER)
    try:
        started = await start_browser_call(
            deps.db, deps.settings, tenant_id=caller.tenant_id, requester=caller.actor, body=body, now=deps.clock()
        )
    except BrowserCallError as err:
        headers = {"Retry-After": RETRY_AFTER_S} if isinstance(err, NoCapacity) else None
        raise ApiError(err.status, err.code, str(err), headers=headers) from err
    for call_id in started.superseded:
        await defer_postcall(deps.jobs, call_id=call_id, tenant_id=caller.tenant_id)
    response.headers["Cache-Control"] = "no-store"
    return TestCallStarted(call_id=started.call_id, offer_url=started.offer_url, expires_at=started.expires_at)
