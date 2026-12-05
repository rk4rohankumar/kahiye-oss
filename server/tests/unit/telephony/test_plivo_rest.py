import base64
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
import respx

from kahiye.telephony.base import CarrierCallState, CarrierCreds
from kahiye.telephony.plivo.applications import PLIVO_API_BASE, PlivoApiError
from kahiye.telephony.plivo.rest import PLIVO_TIMEOUT_S, hangup_call, lookup_call, parse_plivo_time

AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
CREDS = CarrierCreds(UUID("0199a6f0-0000-7000-8000-000000000080"), AUTH_ID, "plivo-test-token", PLIVO_API_BASE)
CALL_UUID = "00000000-0000-4000-8000-000000000001"
CALL = f"/v1/Account/{AUTH_ID}/Call/{CALL_UUID}/"
BASIC = "Basic " + base64.b64encode(f"{AUTH_ID}:plivo-test-token".encode()).decode()
CDR = {
    "answer_time": "2026-09-28 09:59:15+05:30",
    "bill_duration": 60,
    "billed_duration": 60,
    "call_direction": "inbound",
    "call_duration": 45,
    "call_state": "ANSWER",
    "call_uuid": CALL_UUID,
    "end_time": "2026-09-28 10:00:00+05:30",
    "from_number": "919000000002",
    "hangup_cause_code": 4000,
    "hangup_cause_name": "Normal Hangup",
    "hangup_source": "Caller",
    "initiation_time": "2026-09-28 09:59:10+05:30",
    "to_number": "919000000001",
    "total_amount": "0.00475",
}


async def test_hangup_accepts_204_and_404():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.delete(CALL).mock(side_effect=[httpx.Response(204), httpx.Response(404)])
        async with httpx.AsyncClient() as http:
            await hangup_call(http, CREDS, CALL_UUID)
            await hangup_call(http, CREDS, CALL_UUID)
    assert route.call_count == 2


async def test_hangup_raises_on_other_statuses():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(CALL).respond(401, text="Authentication failed")
        async with httpx.AsyncClient() as http:
            with pytest.raises(PlivoApiError, match="Plivo API returned 401: Authentication failed"):
                await hangup_call(http, CREDS, CALL_UUID)


async def test_hangup_refuses_an_empty_call_uuid_before_any_request():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        async with httpx.AsyncClient() as http:
            with pytest.raises(ValueError, match="an empty uuid would hang up every call on the account"):
                await hangup_call(http, CREDS, "")
            with pytest.raises(ValueError, match="an empty uuid"):
                await lookup_call(http, CREDS, "")
        assert plivo.calls.call_count == 0


async def test_lookup_maps_the_cdr():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(CALL).respond(200, json=CDR)
        async with httpx.AsyncClient() as http:
            state = await lookup_call(http, CREDS, CALL_UUID)
    assert state == CarrierCallState(
        "ended", billable_seconds=60, cause_code="4000", ended_at=datetime(2026, 9, 28, 4, 30, tzinfo=UTC)
    )


async def test_lookup_falls_back_to_the_live_endpoint():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        live = plivo.get(CALL, params={"status": "live"}).respond(200, json={"call_status": "in-progress"})
        cdr = plivo.get(CALL).respond(404, json={"error": "not found"})
        async with httpx.AsyncClient() as http:
            assert await lookup_call(http, CREDS, CALL_UUID) == CarrierCallState("live")
    assert (cdr.call_count, live.call_count) == (1, 1)


async def test_lookup_reports_unknown_when_both_404():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(CALL, params={"status": "live"}).respond(404)
        plivo.get(CALL).respond(404)
        async with httpx.AsyncClient() as http:
            assert await lookup_call(http, CREDS, CALL_UUID) == CarrierCallState("unknown")


async def test_lookup_raises_on_other_statuses():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(CALL).respond(500, text="oops")
        async with httpx.AsyncClient() as http:
            with pytest.raises(PlivoApiError, match="Plivo API returned 500: oops"):
                await lookup_call(http, CREDS, CALL_UUID)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.get(CALL, params={"status": "live"}).respond(503, text="busy")
        plivo.get(CALL).respond(404)
        async with httpx.AsyncClient() as http:
            with pytest.raises(PlivoApiError, match="Plivo API returned 503: busy"):
                await lookup_call(http, CREDS, CALL_UUID)


async def test_rest_calls_use_basic_auth_and_the_account_path():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(CALL).respond(204)
        plivo.get(CALL, params={"status": "live"}).respond(404)
        plivo.get(CALL).respond(404)
        async with httpx.AsyncClient() as http:
            await hangup_call(http, CREDS, CALL_UUID)
            await lookup_call(http, CREDS, CALL_UUID)
        requests = [call.request for call in plivo.calls]
    assert [(r.method, str(r.url)) for r in requests] == [
        ("DELETE", f"https://api.plivo.com{CALL}"),
        ("GET", f"https://api.plivo.com{CALL}"),
        ("GET", f"https://api.plivo.com{CALL}?status=live"),
    ]
    assert {r.headers["authorization"] for r in requests} == {BASIC}
    assert {r.extensions["timeout"]["read"] for r in requests} == {PLIVO_TIMEOUT_S} == {10.0}


async def test_lookup_call_by_request_uuid_hits_the_call_url():
    request_uuid = "22222222-2222-4222-8222-222222222201"
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.get(f"/v1/Account/{AUTH_ID}/Call/{request_uuid}/").respond(200, json=CDR | {"billed_duration": 0})
        async with httpx.AsyncClient() as http:
            state = await lookup_call(http, CREDS, request_uuid)
    assert str(route.calls.last.request.url) == f"https://api.plivo.com/v1/Account/{AUTH_ID}/Call/{request_uuid}/"
    assert (state.status, state.billable_seconds, state.cause_code) == ("ended", 0, "4000")


def test_plivo_times_are_utc():
    assert parse_plivo_time("2026-09-27 08:21:42") == datetime(2026, 9, 27, 8, 21, 42, tzinfo=UTC)
    assert parse_plivo_time("2026-09-28 10:00:00+05:30") == datetime(2026, 9, 28, 4, 30, tzinfo=UTC)
    assert parse_plivo_time("") is None
