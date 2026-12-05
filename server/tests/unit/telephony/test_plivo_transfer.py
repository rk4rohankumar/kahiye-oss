import json
from uuid import UUID

import httpx
import pytest
import respx

from kahiye.telephony.base import CarrierCreds
from kahiye.telephony.plivo.adapter import PlivoAdapter
from kahiye.telephony.plivo.applications import PLIVO_API_BASE, PlivoApiError
from kahiye.telephony.plivo.rest import TRANSFER_TIMEOUT_S

AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
CREDS = CarrierCreds(UUID("0199a6f0-0000-7000-8000-000000000080"), AUTH_ID, "plivo-test-token", PLIVO_API_BASE)
CALL_UUID = "00000000-0000-4000-8000-000000000001"
CALL = f"/v1/Account/{AUTH_ID}/Call/{CALL_UUID}/"
XML_URL = "https://voice.example.test/plivo/transfer-xml/v1.TOKEN.MAC"


async def test_transfer_posts_aleg_get_with_the_token_url():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.post(CALL).respond(202, json={"message": "call transferred", "api_id": "x"})
        async with httpx.AsyncClient() as http:
            assert await PlivoAdapter(http).transfer(CREDS, CALL_UUID, XML_URL) == 202
    request = route.calls.last.request
    assert json.loads(request.content) == {"legs": "aleg", "aleg_url": XML_URL, "aleg_method": "GET"}
    assert request.headers["authorization"].startswith("Basic ")


async def test_transfer_non_2xx_raises_and_timeout_is_5_s():
    assert TRANSFER_TIMEOUT_S == 5.0
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.post(CALL).respond(404, text="call not found")
        async with httpx.AsyncClient() as http:
            with pytest.raises(PlivoApiError) as failure:
                await PlivoAdapter(http).transfer(CREDS, CALL_UUID, XML_URL)
    assert failure.value.status_code == 404
    assert route.calls.last.request.extensions["timeout"] == {"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0}


@pytest.mark.parametrize("status", [204, 404])
async def test_stop_stream_accepts_204_and_404(status):
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.delete(f"{CALL}Stream/").respond(status)
        async with httpx.AsyncClient() as http:
            await PlivoAdapter(http).stop_stream(CREDS, CALL_UUID)
    assert route.call_count == 1


async def test_stop_stream_raises_on_other_statuses():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.delete(f"{CALL}Stream/").respond(500, text="boom")
        async with httpx.AsyncClient() as http:
            with pytest.raises(PlivoApiError):
                await PlivoAdapter(http).stop_stream(CREDS, CALL_UUID)
