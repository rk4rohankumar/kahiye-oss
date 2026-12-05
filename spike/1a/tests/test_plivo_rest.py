import json

import httpx
import pytest

from spike1a.plivo_rest import PlivoRest

AUTH = "MAABCDEFGHIJKLMNOPQR"


def client_with(requests: list[httpx.Request], status: int = 200, body: dict | None = None) -> PlivoRest:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=body or {"message": "ok"})

    return PlivoRest(AUTH, "tok", transport=httpx.MockTransport(handler))


async def test_make_call_sends_json_without_plus_signs():
    seen: list[httpx.Request] = []
    rest = client_with(seen, 201, {"message": "call fired", "request_uuid": "r-1"})
    result = await rest.make_call("+919000000081", "+919000000082", "https://h/a", "https://h/h")
    req = seen[0]
    assert req.method == "POST" and req.url.path == f"/v1/Account/{AUTH}/Call/"
    assert json.loads(req.content) == {
        "from": "919000000081", "to": "919000000082", "answer_url": "https://h/a", "answer_method": "POST",
        "hangup_url": "https://h/h", "hangup_method": "POST", "ring_timeout": 30, "time_limit": 600,
    }
    assert req.headers["authorization"].startswith("Basic ")
    assert result == {"status": 201, "body": {"message": "call fired", "request_uuid": "r-1"}}
    await rest.aclose()


async def test_hangup_refuses_an_empty_uuid():
    rest = client_with([])
    with pytest.raises(ValueError):
        await rest.hangup("")
    await rest.aclose()


async def test_paths_for_hangup_transfer_app_and_number():
    seen: list[httpx.Request] = []
    rest = client_with(seen)
    await rest.hangup("c-1")
    await rest.transfer("c-1", "https://h/plivo/transfer.xml")
    await rest.create_app("n", "https://h/a", "https://h/h", "https://h/f")
    await rest.link_number("+919000000081", "app-1")
    await rest.get_call("c-1", live=True)
    assert [(r.method, r.url.path) for r in seen] == [
        ("DELETE", f"/v1/Account/{AUTH}/Call/c-1/"),
        ("POST", f"/v1/Account/{AUTH}/Call/c-1/"),
        ("POST", f"/v1/Account/{AUTH}/Application/"),
        ("POST", f"/v1/Account/{AUTH}/Number/919000000081/"),
        ("GET", f"/v1/Account/{AUTH}/Call/c-1/"),
    ]
    assert json.loads(seen[1].content) == {"legs": "aleg", "aleg_url": "https://h/plivo/transfer.xml", "aleg_method": "GET"}
    app_body = json.loads(seen[2].content)
    # Production serves the fallback XML from static S3, which rejects POST (spec §9.2).
    assert app_body["fallback_answer_url"] == "https://h/f" and app_body["fallback_method"] == "GET"
    assert seen[4].url.params["status"] == "live"
    await rest.aclose()
