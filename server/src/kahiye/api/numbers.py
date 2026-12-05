from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.contracts.opsapi import CarrierAccountView, NumberPatch, NumberRegister, NumberView
from kahiye.core.anchoring import AnchoringRefused, AnchoringUnavailable
from kahiye.tenants import numbers
from kahiye.tenants.numbers import NumberDeps

Deps = Annotated[ApiDeps, Depends(api_deps)]
Reader = Annotated[Principal, Depends(needs("config:read"))]
Writer = Annotated[Principal, Depends(needs("numbers:write"))]


def number_deps(deps: ApiDeps) -> NumberDeps:
    return NumberDeps(deps.db, deps.http, deps.kms, deps.settings, deps.resolve, deps.ip_ranges)


def field_error(loc: str, message: str, kind: str) -> list[dict[str, object]]:
    return [{"loc": ["body", loc], "msg": message, "type": kind}]


async def list_carrier_accounts(deps: Deps, caller: Reader) -> list[CarrierAccountView]:
    return await numbers.list_carrier_accounts(deps.db, caller.tenant_id)


async def list_numbers(deps: Deps, caller: Reader) -> list[NumberView]:
    return await numbers.list_numbers(deps.db, caller.tenant_id)


async def register_number(body: NumberRegister, response: Response, deps: Deps, caller: Writer) -> NumberView:
    try:
        registered, created = await numbers.register(
            number_deps(deps), caller.tenant_id, body, caller.actor, deps.clock()
        )
    except numbers.NumberTaken as err:
        raise ApiError(409, "number_taken", f"{body.e164} is already registered") from err
    except numbers.UnknownCarrierAccount as err:
        detail = field_error("carrier_account_id", "no such carrier account", "unknown_carrier_account")
        raise ApiError(422, "validation_failed", "the request is invalid", detail) from err
    except AnchoringRefused as err:
        raise ApiError(422, "anchoring_refused", str(err)) from err
    except AnchoringUnavailable as err:
        raise ApiError(502, "anchoring_unavailable", "the anchoring check could not run; try again later") from err
    except numbers.VoiceHostMissing as err:
        raise ApiError(422, "voice_host_missing", "the platform's voice host is not configured") from err
    except numbers.AgentNotInbound as err:
        detail = field_error("inbound_default_agent_id", str(err), "agent_not_inbound")
        raise ApiError(422, "agent_not_inbound", str(err), detail) from err
    except numbers.CarrierError as err:
        raise ApiError(502, "carrier_error", "the carrier did not accept the number; try again later") from err
    response.status_code = 201 if created else 200
    return registered


async def patch_number(number_id: UUID, body: NumberPatch, deps: Deps, caller: Writer) -> NumberView:
    try:
        return await numbers.update_number(
            number_deps(deps), caller.tenant_id, number_id, body, caller.actor, deps.clock()
        )
    except numbers.UnknownNumber as err:
        raise ApiError(404, "not_found", "no such number") from err
    except numbers.FallbackNotPublished as err:
        detail = field_error("inbound_enabled", str(err), "fallback_not_published")
        raise ApiError(422, "fallback_not_published", str(err), detail) from err
    except numbers.AgentNotInbound as err:
        detail = field_error("inbound_default_agent_id", str(err), "agent_not_inbound")
        raise ApiError(422, "agent_not_inbound", str(err), detail) from err


def mount(router: APIRouter) -> None:
    router.add_api_route("/carrier-accounts", list_carrier_accounts, methods=["GET"])
    router.add_api_route("/numbers", list_numbers, methods=["GET"])
    router.add_api_route("/numbers", register_number, methods=["POST"], status_code=201)
    router.add_api_route("/numbers/{number_id}", patch_number, methods=["PATCH"])
