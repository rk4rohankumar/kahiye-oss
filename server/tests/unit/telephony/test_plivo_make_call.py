import base64
import json
from uuid import UUID

import httpx
import pytest
import respx

from kahiye.telephony.base import (
    AmbiguousPlacementError,
    CarrierConcurrencyError,
    CarrierCreds,
    DefinitePlacementError,
    OutboundPlacement,
    PlacedCall,
    PlacementError,
)
from kahiye.telephony.plivo.adapter import PlivoAdapter
from kahiye.telephony.plivo.applications import PLIVO_API_BASE
from kahiye.telephony.plivo.rest import PLIVO_TIMEOUT_S, make_call

AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
CREDS = CarrierCreds(UUID("0199a6f0-0000-7000-8000-000000000080"), AUTH_ID, "plivo-test-token", PLIVO_API_BASE)
MAKE_CALL = f"/v1/Account/{AUTH_ID}/Call/"
REQUEST_UUID = "22222222-2222-4222-8222-222222222201"
PLACEMENT = OutboundPlacement(
    from_e164="+919000000001",
    to_e164="+919000000002",
    answer_url="https://voice.example.test/plivo/answer/outbound/v1.TOKEN.MAC",
    hangup_url="https://voice.example.test/plivo/hangup/v1.TOKEN.MAC",
    ring_timeout_s=30,
    time_limit_s=660,
)
FIRED = {"api_id": "33333333-3333-4333-8333-333333333301", "message": "call fired", "request_uuid": REQUEST_UUID}


async def place(response: httpx.Response | Exception) -> PlacedCall:
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.post(MAKE_CALL).mock(side_effect=[response])
        async with httpx.AsyncClient() as http:
            return await make_call(http, CREDS, PLACEMENT)


async def test_make_call_posts_the_proven_json_body():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.post(MAKE_CALL).respond(201, json=FIRED)
        async with httpx.AsyncClient() as http:
            await make_call(http, CREDS, PLACEMENT)
    request = route.calls.last.request
    assert str(request.url) == "https://api.plivo.com/v1/Account/MAXXXXXXXXXXXXXXXXXX/Call/"
    assert (
        request.headers["authorization"] == "Basic " + base64.b64encode(f"{AUTH_ID}:plivo-test-token".encode()).decode()
    )
    assert request.headers["content-type"] == "application/json"
    assert request.extensions["timeout"]["read"] == PLIVO_TIMEOUT_S
    assert json.loads(request.content) == {
        "from": "919000000001",
        "to": "919000000002",
        "answer_url": "https://voice.example.test/plivo/answer/outbound/v1.TOKEN.MAC",
        "answer_method": "POST",
        "hangup_url": "https://voice.example.test/plivo/hangup/v1.TOKEN.MAC",
        "hangup_method": "POST",
        "ring_timeout": 30,
        "time_limit": 660,
    }
    assert route.call_count == 1


@pytest.mark.parametrize("status", [201, 200])
async def test_make_call_returns_the_request_uuid_and_the_body_keys(status):
    placed = await place(httpx.Response(status, json=FIRED))
    assert placed == PlacedCall(REQUEST_UUID, ("api_id", "message", "request_uuid"))


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
async def test_connection_failures_before_send_are_definite(error):
    with pytest.raises(DefinitePlacementError):
        await place(error("refused"))


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
)
async def test_timeouts_after_send_are_ambiguous(error):
    with pytest.raises(AmbiguousPlacementError):
        await place(error("lost"))


@pytest.mark.parametrize("status", [502, 504])
async def test_gateway_errors_are_ambiguous(status):
    with pytest.raises(AmbiguousPlacementError, match=f"Plivo API returned {status}: gateway"):
        await place(httpx.Response(status, text="gateway"))


@pytest.mark.parametrize("status", [400, 401, 404, 500, 503])
async def test_rejections_are_definite(status):
    with pytest.raises(DefinitePlacementError, match=f"Plivo API returned {status}: refused"):
        await place(httpx.Response(status, text="refused"))


async def test_429_is_carrier_concurrency():
    with pytest.raises(CarrierConcurrencyError, match="Plivo API returned 429: too many"):
        await place(httpx.Response(429, text="too many"))


async def test_403_concurrency_limit_breached_is_carrier_concurrency():
    body = {"api_id": "33333333-3333-4333-8333-333333333302", "error": "Concurrency Limit Breached"}
    with pytest.raises(CarrierConcurrencyError, match="Plivo API returned 403: .*Concurrency Limit Breached"):
        await place(httpx.Response(403, json=body))


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(201, json={}),
        httpx.Response(201, json={"request_uuid": ["a", "b"]}),
        httpx.Response(201, json={"request_uuid": ""}),
        httpx.Response(201, json=[REQUEST_UUID]),
        httpx.Response(201, text="call fired"),
    ],
)
async def test_201_without_a_request_uuid_is_ambiguous(response):
    with pytest.raises(AmbiguousPlacementError, match="accepted without a request_uuid"):
        await place(response)


def test_placement_errors_share_a_base():
    assert all(
        issubclass(error, PlacementError)
        for error in (DefinitePlacementError, AmbiguousPlacementError, CarrierConcurrencyError)
    )


def test_placement_repr_hides_the_token_urls():
    assert "TOKEN" not in repr(PLACEMENT)
    assert "+919000000002" in repr(PLACEMENT)


async def test_adapter_place_call_returns_the_placed_call():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.post(MAKE_CALL).respond(201, json=FIRED)
        async with httpx.AsyncClient() as http:
            placed = await PlivoAdapter(http).place_call(CREDS, PLACEMENT)
    assert placed == PlacedCall(REQUEST_UUID, ("api_id", "message", "request_uuid"))
