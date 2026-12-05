import asyncio
import gzip
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Literal
from uuid import UUID

import httpx
import pytest
import respx

from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import SECRET_CACHE_MAX, LookupClient, LookupResult, LookupTarget
from kahiye.contracts.lookup import LOOKUP_VERSION, LookupRequest
from kahiye.core.kms import LocalKms, secret_context
from kahiye.core.safe_http import SafeHttp
from kahiye.core.signing import verify

TENANT, INTEGRATION = UUID(int=7), UUID(int=8)
CURRENT, PREVIOUS, AUTH = UUID(int=11), UUID(int=12), UUID(int=13)
KMS = LocalKms(bytes(range(32)))
URL = "https://lookup.example.test/kahiye/lookup"
TARGET = "https://203.0.113.10:443/kahiye/lookup"
REQUEST_ID = re.compile(r"^req_[0-9a-f]{20}$")
REQUEST = LookupRequest.model_validate(
    {
        "version": LOOKUP_VERSION,
        "request_id": "req_00000000000000000000",
        "call": {
            "id": str(UUID(int=99)),
            "direction": "inbound",
            "from": "+919000000011",
            "to": "+919000000001",
            "number_id": str(UUID(int=98)),
            "is_test": False,
        },
        "contact": {"phone": "+919000000011", "external_id": None, "contact_id": None},
    }
)
CONTACT = {"external_id": "E1", "name": "Test Person", "attributes": {"plan": "plus"}}


def sealed(secret_id: UUID, plaintext: str) -> tuple[UUID, bytes]:
    return secret_id, KMS.encrypt(plaintext.encode(), secret_context(TENANT, secret_id))[0]


def target(
    *, auth_type: Literal["none", "bearer", "header"] = "none", header_name: str | None = None, url: str = URL
) -> LookupTarget:
    return LookupTarget(
        integration_id=INTEGRATION,
        url=url,
        signing_secrets=(sealed(CURRENT, "whsec_current"), sealed(PREVIOUS, "whsec_previous")),
        auth_type=auth_type,
        header_name=header_name,
        auth_secret=sealed(AUTH, "tok_abc") if auth_type != "none" else None,
    )


class Resolver:
    def __init__(self, answer: str = "203.0.113.10") -> None:
        self.answer = answer

    async def __call__(self, host: str, port: int) -> list[str]:
        return [self.answer]


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


def client(http: httpx.AsyncClient, *, answer: str = "203.0.113.10", **kwargs: Any) -> LookupClient:
    return LookupClient(SafeHttp(http, resolver=Resolver(answer)), KMS, kwargs.pop("breakers", Breakers()), **kwargs)


async def inbound(lookup: LookupClient, **kwargs: Any) -> LookupResult:
    values: dict[str, Any] = {"budget_ms": 1500, "connect_ms": 500, "retries": 0} | kwargs
    return await lookup.lookup(TENANT, values.pop("target", target()), REQUEST, **values)


async def test_not_configured_without_a_target(http):
    result = await client(http).lookup(TENANT, None, REQUEST, budget_ms=1500, connect_ms=500, retries=0)
    assert (result.outcome, result.response, result.trace.outcome) == ("not_configured", None, "not_configured")


async def test_request_is_signed_with_current_and_previous_secret(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(200, json={"found": False})
        result = await inbound(client(http))
    sent = route.calls.last.request
    signature = sent.headers["X-Kahiye-Signature"]
    assert signature.count("v1=") == 2
    now = int(time.time())
    assert verify(signature, sent.content, "whsec_current", now=now)
    assert verify(signature, sent.content, "whsec_previous", now=now)
    assert not verify(signature, sent.content, "whsec_other", now=now)
    body = json.loads(sent.content)
    assert REQUEST_ID.match(sent.headers["X-Kahiye-Request-Id"])
    assert body["request_id"] == sent.headers["X-Kahiye-Request-Id"]
    assert (body["version"], body["call"]["from"]) == (LOOKUP_VERSION, "+919000000011")
    assert sent.headers["Content-Type"] == "application/json"
    assert "Authorization" not in sent.headers
    assert (result.outcome, result.trace.http_status, result.trace.attempt) == ("unmatched", 200, 1)


async def test_bearer_and_custom_header_auth(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(200, json={"found": False})
        await inbound(client(http), target=target(auth_type="bearer"))
        bearer = route.calls.last.request.headers
        await inbound(client(http), target=target(auth_type="header", header_name="X-Api-Key"))
        custom = route.calls.last.request.headers
    assert bearer["Authorization"] == "Bearer tok_abc"
    assert (custom["X-Api-Key"], "Authorization" in custom) == ("tok_abc", False)


async def test_secrets_are_decrypted_once_per_five_minutes(http):
    calls: list[UUID] = []

    class CountingKms(LocalKms):
        def decrypt(self, ciphertext: bytes, context: Any) -> bytes:
            calls.append(UUID(context["secret_id"]))
            return super().decrypt(ciphertext, context)

    now = [1000.0]
    lookup = LookupClient(
        SafeHttp(http, resolver=Resolver()), CountingKms(bytes(range(32))), Breakers(), clock=lambda: now[0]
    )
    with respx.mock() as mock:
        mock.post(TARGET).respond(200, json={"found": False})
        await inbound(lookup, target=target(auth_type="bearer"))
        await inbound(lookup, target=target(auth_type="bearer"))
        assert sorted(calls) == [CURRENT, PREVIOUS, AUTH]
        now[0] += 301
        await inbound(lookup, target=target(auth_type="bearer"))
    assert len(calls) == 6


async def test_matched_ambiguous_unmatched_and_404(http):
    two = {"found": True, "candidates": [CONTACT, {"external_id": "E2", "name": "Other Person"}]}
    one = {"found": True, "candidates": [CONTACT]}
    with respx.mock() as mock:
        mock.post(TARGET).mock(
            side_effect=[
                httpx.Response(200, json={"found": True, "contact": CONTACT, "routing": {"agent": "checkin"}}),
                httpx.Response(200, json=two),
                httpx.Response(200, json=one),
                httpx.Response(200, json={"found": False}),
                httpx.Response(404),
            ]
        )
        lookup = client(http)
        matched, ambiguous, single, unmatched, missing = [await inbound(lookup) for _ in range(5)]
    assert matched.outcome == "matched" and matched.response and matched.response.contact
    assert matched.response.routing and matched.response.routing.agent == "checkin"
    assert matched.response.contact.first_name == "Test"
    assert ambiguous.outcome == "ambiguous" and ambiguous.response and ambiguous.response.candidates
    assert len(ambiguous.response.candidates) == 2
    assert single.outcome == "matched" and single.response and single.response.contact
    assert (single.response.contact.external_id, single.response.candidates) == ("E1", None)
    assert (unmatched.outcome, unmatched.trace.http_status) == ("unmatched", 200)
    assert (missing.outcome, missing.trace.http_status, missing.response) == ("unmatched", 404, None)


async def test_slow_drip_body_times_out_inside_the_budget(http):
    async def drip():
        while True:
            yield b" "
            await asyncio.sleep(0.1)

    with respx.mock() as mock:
        mock.post(TARGET).mock(side_effect=lambda request: httpx.Response(200, content=drip()))
        started = time.monotonic()
        result = await inbound(client(http), budget_ms=400)
    elapsed = time.monotonic() - started
    assert (result.outcome, result.trace.outcome) == ("timeout", "timeout")
    assert elapsed < 0.4 + 0.05
    assert result.trace.latency_ms is not None and result.trace.latency_ms < 450


async def test_oversize_body_is_error(http):
    body = json.dumps({"found": True, "contact": CONTACT, "variables": {"pad": "x" * 33_000}}).encode()
    with respx.mock() as mock:
        mock.post(TARGET).respond(200, content=body)
        result = await inbound(client(http))
    assert (result.outcome, result.response, result.trace.http_status) == ("error", None, 200)


async def test_html_body_is_error(http):
    with respx.mock() as mock:
        mock.post(TARGET).respond(200, html="<html><body>Login</body></html>")
        result = await inbound(client(http))
    assert (result.outcome, result.response) == ("error", None)


@pytest.mark.parametrize(
    "body",
    [
        b'{"found": true, "contact": {"name": "A", "attributes": {"n": ' + b"9" * 5000 + b"}}}",
        b'{"found": true, "variables": {"x": NaN}}',
        b'{"found": true, "candidates": [{}, {}, {}, {}]}',
        b'{"found": true, "contact": {"timezone": "Not/AZone"}}',
        b'{"found": true, "variables": {"nested": {"a": 1}}}',
        b"[1, 2]",
        b'"found"',
        b"\xff\xfe{}",
        b"[" * 100_000 + b"]" * 100_000,
    ],
    ids=["huge-int", "nan", "four-candidates", "bad-timezone", "nested-variable", "list", "string", "bad-utf8", "deep"],
)
async def test_unparseable_or_invalid_body_is_error_never_raised(http, body):
    lookup = LookupClient(SafeHttp(http, resolver=Resolver(), max_body_bytes=1_000_000), KMS, Breakers())
    with respx.mock() as mock:
        mock.post(TARGET).respond(200, content=body)
        result = await inbound(lookup)
    assert (result.outcome, result.response) == ("error", None)


async def test_private_address_is_error(http):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*")
        result = await inbound(client(http, answer="10.0.0.5"))
    assert (result.outcome, result.trace.http_status, route.call_count) == ("error", None, 0)


async def test_401_calls_the_auth_hook_once_and_is_error(http):
    alerts: list[tuple[UUID, UUID]] = []

    async def on_auth_failure(tenant_id: UUID, integration_id: UUID) -> None:
        alerts.append((tenant_id, integration_id))

    with respx.mock() as mock:
        route = mock.post(TARGET).respond(401)
        result = await inbound(client(http, on_auth_failure=on_auth_failure), retries=2)
    await asyncio.sleep(0)
    assert (result.outcome, result.trace.http_status, route.call_count) == ("error", 401, 1)
    assert alerts == [(TENANT, INTEGRATION)]


async def test_a_failing_auth_hook_does_not_fail_the_lookup(http):
    async def on_auth_failure(tenant_id: UUID, integration_id: UUID) -> None:
        raise RuntimeError("queue down")

    with respx.mock() as mock:
        mock.post(TARGET).respond(403)
        result = await inbound(client(http, on_auth_failure=on_auth_failure))
    assert (result.outcome, result.trace.http_status) == ("error", 403)


async def test_outbound_retries_twice_on_5xx_with_backoff(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(503)
        started = time.monotonic()
        result = await inbound(client(http), budget_ms=5000, connect_ms=None, retries=2)
    elapsed = time.monotonic() - started
    ids = {call.request.headers["X-Kahiye-Request-Id"] for call in route.calls}
    assert (result.outcome, result.trace.http_status, result.trace.attempt) == ("error", 503, 3)
    assert (route.call_count, len(ids)) == (3, 3)
    assert 0.6 <= elapsed < 1.5


async def test_retry_after_a_connection_error_can_succeed(http):
    with respx.mock() as mock:
        mock.post(TARGET).mock(side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json={"found": False})])
        result = await inbound(client(http), budget_ms=5000, connect_ms=None, retries=2)
    assert (result.outcome, result.trace.attempt) == ("unmatched", 2)


async def test_4xx_other_than_404_is_not_retried(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(422)
        result = await inbound(client(http), budget_ms=5000, connect_ms=None, retries=2)
    assert (result.outcome, result.trace.http_status, route.call_count) == ("error", 422, 1)


async def test_the_deadline_caps_all_attempts(http):
    sent: list[httpx.Request] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        await asyncio.sleep(10)
        return httpx.Response(200, json={"found": False})

    with respx.mock(assert_all_called=False) as mock:
        mock.post(TARGET).mock(side_effect=slow)
        started = time.monotonic()
        result = await inbound(client(http), budget_ms=400, connect_ms=None, retries=2, deadline=time.monotonic() + 0.6)
    elapsed = time.monotonic() - started
    assert (result.outcome, result.trace.attempt, len(sent)) == ("timeout", 1, 1)
    assert elapsed < 0.65


async def test_open_breaker_skips_the_call(http):
    breakers = Breakers()
    for _ in range(5):
        breakers.record(INTEGRATION, False, time.monotonic())
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*")
        result = await inbound(client(http, breakers=breakers))
    assert (result.outcome, result.trace.outcome, route.call_count) == ("circuit_open", "circuit_open", 0)


async def test_failed_attempts_feed_the_breaker(http):
    breakers = Breakers()
    with respx.mock() as mock:
        mock.post(TARGET).respond(500)
        lookup = client(http, breakers=breakers)
        await inbound(lookup, budget_ms=5000, retries=2)
        await inbound(lookup, budget_ms=5000, retries=1)
        result = await inbound(lookup)
    assert result.outcome == "circuit_open"


async def test_hang_fault_ends_at_the_budget(http):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*")
        started = time.monotonic()
        result = await inbound(client(http), budget_ms=300, hang=True)
    assert (result.outcome, route.call_count) == ("timeout", 0)
    assert 0.3 <= time.monotonic() - started < 0.35


async def test_a_gzip_response_is_error(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(
            200, content=gzip.compress(b'{"found": false}'), headers={"Content-Encoding": "gzip"}
        )
        result = await inbound(client(http))
    assert route.calls.last.request.headers["Accept-Encoding"] == "identity"
    assert (result.outcome, result.response) == ("error", None)


async def test_a_slow_auth_hook_does_not_delay_the_lookup(http):
    finished = asyncio.Event()

    async def on_auth_failure(tenant_id: UUID, integration_id: UUID) -> None:
        await asyncio.sleep(0.5)
        finished.set()

    with respx.mock() as mock:
        mock.post(TARGET).respond(401)
        started = time.monotonic()
        result = await inbound(client(http, on_auth_failure=on_auth_failure))
        assert time.monotonic() - started < 0.2
    assert (result.outcome, finished.is_set()) == ("error", False)
    await asyncio.wait_for(finished.wait(), 1)


async def test_the_secret_cache_is_bounded_and_drops_expired_entries(http):
    now = [0.0]
    lookup = LookupClient(SafeHttp(http, resolver=Resolver()), KMS, Breakers(), clock=lambda: now[0])
    for n in range(SECRET_CACHE_MAX + 50):
        await lookup._unseal(TENANT, sealed(UUID(int=1000 + n), f"s{n}"))
    assert len(lookup._secrets) <= SECRET_CACHE_MAX
    now[0] += 301
    await lookup._unseal(TENANT, sealed(UUID(int=5), "fresh"))
    assert list(lookup._secrets) == [(TENANT, UUID(int=5))]


async def test_drain_waits_for_pending_auth_alerts(http):
    finished = asyncio.Event()

    async def on_auth_failure(tenant_id: UUID, integration_id: UUID) -> None:
        await asyncio.sleep(0.05)
        finished.set()

    lookup = client(http, on_auth_failure=on_auth_failure)
    with respx.mock() as mock:
        mock.post(TARGET).respond(401)
        await inbound(lookup)
    assert not finished.is_set()
    await lookup.drain()
    assert finished.is_set()
    await lookup.drain()


async def test_replaying_lookup_asks_once():
    from kahiye.callee.lookup import LookupClient, LookupResult, ReplayingLookup
    from kahiye.contracts.callsetup import LookupTrace

    asked: list[int] = []

    class Inner(LookupClient):
        async def lookup(self, *args, **kwargs) -> LookupResult:  # type: ignore[override]
            asked.append(1)
            return LookupResult("unmatched", None, LookupTrace(outcome="unmatched"))

    replay = ReplayingLookup(Inner(None, None, None))  # type: ignore[arg-type]
    kwargs = {"budget_ms": 5000, "connect_ms": None, "retries": 2}
    first = await replay.lookup(UUID(int=1), None, None, **kwargs)  # type: ignore[arg-type]
    second = await replay.lookup(UUID(int=1), None, None, **kwargs)  # type: ignore[arg-type]
    assert first is second and len(asked) == 1
