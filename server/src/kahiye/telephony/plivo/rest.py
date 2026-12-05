from datetime import UTC, datetime

import httpx

from kahiye.telephony.base import (
    AmbiguousPlacementError,
    CarrierCallState,
    CarrierConcurrencyError,
    CarrierCreds,
    DefinitePlacementError,
    OutboundPlacement,
    PlacedCall,
)
from kahiye.telephony.plivo.applications import PlivoApiError

PLIVO_TIMEOUT_S = 10.0
TRANSFER_TIMEOUT_S = 5.0
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def parse_plivo_time(value: str) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)


def _call_url(creds: CarrierCreds, call_uuid: str) -> str:
    if not call_uuid:
        raise ValueError("call_uuid is required: an empty uuid would hang up every call on the account")
    return f"{creds.api_base}/v1/Account/{creds.auth_id}/Call/{call_uuid}/"


async def hangup_call(http: httpx.AsyncClient, creds: CarrierCreds, call_uuid: str) -> None:
    url = _call_url(creds, call_uuid)
    response = await http.delete(url, auth=(creds.auth_id, creds.auth_token), timeout=PLIVO_TIMEOUT_S)
    if response.status_code not in (204, 404):
        raise PlivoApiError(response.status_code, response.text)


async def transfer_call(http: httpx.AsyncClient, creds: CarrierCreds, call_uuid: str, xml_url: str) -> int:
    body = {"legs": "aleg", "aleg_url": xml_url, "aleg_method": "GET"}
    auth = (creds.auth_id, creds.auth_token)
    response = await http.post(_call_url(creds, call_uuid), json=body, auth=auth, timeout=TRANSFER_TIMEOUT_S)
    if not response.is_success:
        raise PlivoApiError(response.status_code, response.text)
    return response.status_code


async def stop_stream(http: httpx.AsyncClient, creds: CarrierCreds, call_uuid: str) -> None:
    url = f"{_call_url(creds, call_uuid)}Stream/"
    response = await http.delete(url, auth=(creds.auth_id, creds.auth_token), timeout=PLIVO_TIMEOUT_S)
    if response.status_code not in (204, 404):
        raise PlivoApiError(response.status_code, response.text)


async def lookup_call(http: httpx.AsyncClient, creds: CarrierCreds, call_uuid: str) -> CarrierCallState:
    url, auth = _call_url(creds, call_uuid), (creds.auth_id, creds.auth_token)
    response = await http.get(url, auth=auth, timeout=PLIVO_TIMEOUT_S)
    if response.status_code == 200:
        cdr = response.json()
        code = cdr.get("hangup_cause_code")
        return CarrierCallState(
            "ended",
            billable_seconds=cdr.get("billed_duration"),
            cause_code=None if code is None else str(code),
            ended_at=parse_plivo_time(cdr.get("end_time") or ""),
        )
    if response.status_code != 404:
        raise PlivoApiError(response.status_code, response.text)
    response = await http.get(url, params={"status": "live"}, auth=auth, timeout=PLIVO_TIMEOUT_S)
    if response.status_code in (200, 404):
        return CarrierCallState("live" if response.status_code == 200 else "unknown")
    raise PlivoApiError(response.status_code, response.text)


async def make_call(http: httpx.AsyncClient, creds: CarrierCreds, req: OutboundPlacement) -> PlacedCall:
    body = {
        "from": req.from_e164.removeprefix("+"),
        "to": req.to_e164.removeprefix("+"),
        "answer_url": req.answer_url,
        "answer_method": "POST",
        "hangup_url": req.hangup_url,
        "hangup_method": "POST",
        "ring_timeout": req.ring_timeout_s,
        "time_limit": req.time_limit_s,
    }
    url = f"{creds.api_base}/v1/Account/{creds.auth_id}/Call/"
    try:
        response = await http.post(url, json=body, auth=(creds.auth_id, creds.auth_token), timeout=PLIVO_TIMEOUT_S)
    except NOT_SENT as err:
        raise DefinitePlacementError(repr(err)) from err
    except httpx.TransportError as err:
        raise AmbiguousPlacementError(repr(err)) from err
    if response.is_success:
        try:
            accepted = response.json()
        except ValueError:
            accepted = None
        if not isinstance(accepted, dict):
            accepted = {}
        if isinstance(request_uuid := accepted.get("request_uuid"), str) and request_uuid:
            return PlacedCall(request_uuid, tuple(sorted(accepted)))
        raise AmbiguousPlacementError("accepted without a request_uuid")
    error = str(PlivoApiError(response.status_code, response.text))
    if response.status_code == 429 or "concurrency limit breached" in response.text.casefold():
        raise CarrierConcurrencyError(error)
    if response.status_code in (502, 504):
        raise AmbiguousPlacementError(error)
    raise DefinitePlacementError(error)
