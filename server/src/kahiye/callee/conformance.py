"""The lookup.v1 conformance suite (§7.1): runs the packaged cases against a tenant endpoint.

The cases ship as package data (conformance_cases/); contracts/conformance/lookup/ is the byte-identical published copy.
"""

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from kahiye.callee.lookup import new_request_id, parse_response
from kahiye.contracts.lookup import LOOKUP_VERSION, LookupRequest, LookupResponse
from kahiye.core.safe_http import SafeHttp, SafeResponse, UnsafeUrl
from kahiye.core.signing import SIGNATURE_HEADER, sign

CASES: Traversable = files("kahiye.callee") / "conformance_cases"
MAX_BODY_BYTES = 32_768
STALE_S = 600
WRONG_SECRET = "whsec_conformance_wrong_secret"
CALLED_NUMBER = "+919000000090"
Poster = Callable[[str, bytes, Mapping[str, str]], Awaitable[SafeResponse]]


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status_in: list[int]
    body: Literal["lookup_response", "any", "unmatched"]
    max_ms: int | None = None
    max_bytes: int | None = None


class ConformanceCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    phone: str
    signature: Literal["valid", "invalid", "stale", "missing", "tampered"]
    expect: Expectation


@dataclass(frozen=True)
class CaseResult:
    name: str
    passed: bool
    detail: str
    status: int | None = None
    elapsed_ms: int | None = None
    response: LookupResponse | None = None


@dataclass(frozen=True)
class ConformanceReport:
    cases: list[CaseResult]
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and bool(self.cases) and all(case.passed for case in self.cases)


def load_cases(cases_dir: Traversable = CASES) -> list[ConformanceCase]:
    paths = sorted((p for p in cases_dir.iterdir() if p.name.endswith(".json")), key=lambda p: p.name)
    return [ConformanceCase.model_validate_json(path.read_bytes()) for path in paths]


def safe_poster(
    http: SafeHttp, *, auth: Mapping[str, str] | None = None, total_timeout_s: float | None = None
) -> Poster:
    """Production transport: every tenant URL goes through safe_http, with the integration's auth headers."""

    async def post(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        return await http.post(url, content=body, headers={**(auth or {}), **headers}, total_timeout_s=total_timeout_s)

    return post


def local_poster(http: httpx.AsyncClient) -> Poster:
    """A plain httpx transport for a loopback example server in dev and test; never for tenant URLs."""

    async def post(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        response = await http.post(url, content=body, headers=dict(headers))
        content = response.content
        return SafeResponse(response.status_code, content[:MAX_BODY_BYTES], len(content) > MAX_BODY_BYTES)

    return post


def _request(phone: str, request_id: str) -> bytes:
    request = LookupRequest.model_validate(
        {
            "version": LOOKUP_VERSION,
            "request_id": request_id,
            "call": {
                "id": "0192f3a1-c7b2-7e0f-9a1d-5b8c2d4e6f70",
                "direction": "inbound",
                "from": phone,
                "to": CALLED_NUMBER,
                "number_id": "0192f3a1-0000-7000-8000-000000000001",
                "campaign": None,
                "is_test": True,
            },
            "contact": {"phone": phone, "external_id": None, "contact_id": None},
        }
    )
    return request.model_dump_json().encode()


def _check(case: ConformanceCase, response: SafeResponse, elapsed_ms: int) -> tuple[str | None, LookupResponse | None]:
    expect = case.expect
    if response.status_code not in expect.status_in:
        return f"status {response.status_code}, expected one of {', '.join(map(str, expect.status_in))}", None
    if expect.max_ms is not None and elapsed_ms > expect.max_ms:
        return f"answered in {elapsed_ms} ms, over {expect.max_ms} ms", None
    if expect.max_bytes is not None and (response.truncated or len(response.body) > expect.max_bytes):
        return f"body over {expect.max_bytes} bytes", None
    if expect.body == "any" or response.status_code == 404:
        return None, None
    if response.truncated:
        return f"body over {MAX_BODY_BYTES} bytes", None
    try:
        parsed = parse_response(response.body)
    except (ValueError, RecursionError) as err:
        return f"body is not a lookup.v1 response: {str(err).splitlines()[0]}", None
    if expect.body == "unmatched" and parsed.found:
        return f"{case.phone} is reserved and must be unmatched, got found=true", parsed
    return None, parsed


async def _run_case(
    case: ConformanceCase, url: str, secret: str, post: Poster, now: Callable[[], int], clock: Callable[[], float]
) -> CaseResult:
    request_id = new_request_id()
    body = _request(case.phone, request_id)
    t = now() - STALE_S if case.signature == "stale" else now()
    signer = WRONG_SECRET if case.signature == "invalid" else secret
    headers = {"Content-Type": "application/json", "X-Kahiye-Request-Id": request_id}
    if case.signature != "missing":
        headers[SIGNATURE_HEADER] = sign([signer], body, t)
    if case.signature == "tampered":
        body = body.replace(b'"is_test":true', b'"is_test":false')
    started = clock()
    try:
        response = await post(url, body, headers)
    except UnsafeUrl:
        raise
    except Exception as err:
        return CaseResult(case.name, False, f"request failed: {type(err).__name__}: {err}".rstrip(": "))
    elapsed_ms = round((clock() - started) * 1000)
    problem, parsed = _check(case, response, elapsed_ms)
    detail = problem or f"status {response.status_code} in {elapsed_ms} ms"
    return CaseResult(case.name, problem is None, detail, response.status_code, elapsed_ms, parsed)


async def run_conformance(
    url: str,
    secret: str,
    post: Poster,
    *,
    now: Callable[[], int],
    cases_dir: Traversable = CASES,
    clock: Callable[[], float] = time.perf_counter,
) -> ConformanceReport:
    """Never raises for endpoint misbehaviour: each failure is a failed case with a one-line detail.

    An unsafe URL (not https, or resolving to a blocked address) stops the run with one report-level error.
    """
    results = []
    for case in load_cases(cases_dir):
        try:
            results.append(await _run_case(case, url, secret, post, now, clock))
        except UnsafeUrl as err:
            return ConformanceReport([], error=f"unsafe URL: {err}")
    return ConformanceReport(results)
