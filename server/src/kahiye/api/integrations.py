"""The tenant lookup integration (§7.1): configure, rotate the signing secret, delete and "Test connection"."""

import asyncio
import time
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Response

from kahiye.api.contacts import Deps, gated
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.callee.conformance import ConformanceReport as SuiteReport
from kahiye.callee.conformance import load_cases, run_conformance, safe_poster
from kahiye.contracts.integrationsapi import (
    ConformanceCase,
    ConformanceReport,
    LookupIntegrationPut,
    LookupIntegrationView,
)
from kahiye.core.safe_http import UnsafeUrl
from kahiye.tenants.integrations import (
    TokenRequired,
    delete_lookup,
    get_lookup,
    load_lookup_test,
    lookup_test_slot,
    mark_conformance,
    put_lookup,
    rotate_lookup_secret,
)

CASE_TIMEOUT_S = 5.0
TEST_MARGIN_S = 5.0

Reader = Annotated[Principal, Depends(gated("config:read"))]
Writer = Annotated[Principal, Depends(gated("integrations:write"))]


def not_found() -> ApiError:
    return ApiError(404, "not_found", "no lookup integration is configured")


def unsafe_url(reason: str) -> ApiError:
    return ApiError(422, "unsafe_url", reason, [{"loc": ["body", "url"], "msg": reason, "type": "unsafe_url"}])


async def get_integration(deps: Deps, caller: Reader) -> LookupIntegrationView:
    if (view := await get_lookup(deps.db, caller.tenant_id)) is None:
        raise not_found()
    return view


async def put_integration(
    body: LookupIntegrationPut, response: Response, deps: Deps, caller: Writer
) -> LookupIntegrationView:
    """Resolves and vets the URL without sending anything to it."""
    try:
        await deps.safe_http.check_url(body.url)
    except UnsafeUrl as err:
        raise unsafe_url(str(err)) from err
    except (OSError, TimeoutError) as err:
        raise unsafe_url(f"{urlsplit(body.url).hostname} does not resolve") from err
    try:
        view, created = await put_lookup(deps.db, deps.kms, caller.tenant_id, caller.actor, body)
    except TokenRequired:
        message = f"{body.auth.type} auth needs a token"
        errors = [{"loc": ["body", "auth", "token"], "msg": message, "type": "token_required"}]
        raise ApiError(422, "token_required", message, errors) from None
    response.status_code = 201 if created else 200
    return view


async def run_lookup_test(deps: Deps, caller: Writer) -> ConformanceReport:
    """Runs the conformance suite against the stored URL with the stored auth; a pass enables the integration.
    One run per tenant at a time (409 test_running), bounded overall by the per-case budget (504 test_timeout)."""
    async with lookup_test_slot(deps.db, caller.tenant_id) as free:
        if not free:
            raise ApiError(409, "test_running", "a connection test is already running for this workspace")
        tested = await load_lookup_test(deps.db, deps.kms, caller.tenant_id)
        if tested is None:
            raise not_found()
        post = safe_poster(deps.safe_http, auth=tested.headers, total_timeout_s=CASE_TIMEOUT_S)
        budget_s = len(load_cases()) * CASE_TIMEOUT_S + TEST_MARGIN_S
        try:
            async with asyncio.timeout(budget_s):
                report = await run_conformance(tested.url, tested.signing_secret, post, now=lambda: int(time.time()))
        except TimeoutError:
            message = f"the test took longer than {budget_s:g} s"
            timed_out = SuiteReport([], error=message)
            await mark_conformance(
                deps.db, caller.tenant_id, tested.integration_id, timed_out, actor=caller.actor, tested=tested
            )
            raise ApiError(504, "test_timeout", message) from None
        await mark_conformance(
            deps.db, caller.tenant_id, tested.integration_id, report, actor=caller.actor, tested=tested
        )
    if report.error is not None:
        raise unsafe_url(report.error)
    return ConformanceReport(
        passed=report.passed,
        cases=[ConformanceCase(name=case.name, passed=case.passed, detail=case.detail) for case in report.cases],
        checked_at=deps.clock(),
    )


async def rotate_signing_secret(deps: Deps, caller: Writer) -> LookupIntegrationView:
    if (view := await rotate_lookup_secret(deps.db, deps.kms, caller.tenant_id, caller.actor)) is None:
        raise not_found()
    return view


async def delete_integration(deps: Deps, caller: Writer) -> Response:
    if not await delete_lookup(deps.db, caller.tenant_id, caller.actor):
        raise not_found()
    return Response(status_code=204)


def mount(router: APIRouter) -> None:
    router.add_api_route("/integrations/lookup", get_integration, methods=["GET"])
    router.add_api_route("/integrations/lookup", put_integration, methods=["PUT"])
    router.add_api_route("/integrations/lookup", delete_integration, methods=["DELETE"], status_code=204)
    router.add_api_route("/integrations/lookup/test", run_lookup_test, methods=["POST"])
    router.add_api_route("/integrations/lookup/signing-secret", rotate_signing_secret, methods=["POST"])
