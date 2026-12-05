import base64
import json

import httpx
import pytest
import respx

from kahiye.telephony.plivo.applications import PLIVO_API_BASE, PlivoApiError, link_number, upsert_application

AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
TOKEN = "plivo-test-token"
APP_ID = "11111111111111111"
ACCOUNT = f"/v1/Account/{AUTH_ID}"
BASIC = "Basic " + base64.b64encode(f"{AUTH_ID}:{TOKEN}".encode()).decode()
URLS = {
    "answer_url": "https://voice.example.test/plivo/answer",
    "hangup_url": "https://voice.example.test/plivo/hangup",
    "fallback_answer_url": "",
}
BODY = URLS | {"answer_method": "POST", "hangup_method": "POST", "fallback_method": "GET"}


async def upsert(app_id: str | None) -> str:
    async with httpx.AsyncClient() as client:
        return await upsert_application(
            client,
            api_base=PLIVO_API_BASE,
            auth_id=AUTH_ID,
            auth_token=TOKEN,
            app_id=app_id,
            app_name="kahiye-dev-demo",
            **URLS,
        )


async def link(e164: str) -> None:
    async with httpx.AsyncClient() as client:
        await link_number(client, api_base=PLIVO_API_BASE, auth_id=AUTH_ID, auth_token=TOKEN, e164=e164, app_id=APP_ID)


def sent(route: respx.Route) -> tuple[str, dict]:
    request = route.calls.last.request
    return request.headers["authorization"], json.loads(request.content)


async def test_upsert_creates_an_application_with_urls_and_methods():
    assert PLIVO_API_BASE == "https://api.plivo.com"
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        create = plivo.post(f"{ACCOUNT}/Application/").respond(
            201, json={"message": "created", "app_id": APP_ID, "api_id": "api-1"}
        )
        assert await upsert(None) == APP_ID
    assert sent(create) == (BASIC, BODY | {"app_name": "kahiye-dev-demo"})


async def test_upsert_updates_an_existing_application():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        update = plivo.post(f"{ACCOUNT}/Application/{APP_ID}/").respond(202, json={"message": "changed"})
        assert await upsert(APP_ID) == APP_ID
    assert sent(update) == (BASIC, BODY)


async def test_upsert_recreates_when_the_application_is_gone():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        update = plivo.post(f"{ACCOUNT}/Application/{APP_ID}/").respond(404, json={"error": "not found"})
        create = plivo.post(f"{ACCOUNT}/Application/").respond(201, json={"app_id": "22222222222222222"})
        assert await upsert(APP_ID) == "22222222222222222"
    assert (update.call_count, create.call_count) == (1, 1)
    assert sent(create) == (BASIC, BODY | {"app_name": "kahiye-dev-demo"})


async def test_link_number_posts_app_id_to_the_number_without_plus():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        route = plivo.post(f"{ACCOUNT}/Number/919000000001/").respond(202, json={"message": "changed"})
        await link("+919000000001")
    assert sent(route) == (BASIC, {"app_id": APP_ID})


async def test_unexpected_status_raises_plivo_api_error():
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.post(f"{ACCOUNT}/Application/").respond(401, json={"error": "authentication failed"})
        with pytest.raises(PlivoApiError, match="401") as raised:
            await upsert(None)
    assert (raised.value.status_code, raised.value.body) == (401, '{"error":"authentication failed"}')
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.post(f"{ACCOUNT}/Application/{APP_ID}/").respond(500, text="boom")
        with pytest.raises(PlivoApiError, match="500"):
            await upsert(APP_ID)
    with respx.mock(base_url=PLIVO_API_BASE) as plivo:
        plivo.post(f"{ACCOUNT}/Number/919000000001/").respond(404, json={"error": "not found"})
        with pytest.raises(PlivoApiError, match="404"):
            await link("+919000000001")
