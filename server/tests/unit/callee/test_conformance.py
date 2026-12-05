import json
from collections.abc import Mapping
from pathlib import Path

import httpx
import lookup_server
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from kahiye.callee.conformance import CASES, Poster, local_poster, run_conformance, safe_poster
from kahiye.core.safe_http import SafeHttp, SafeResponse
from kahiye.core.signing import SIGNATURE_HEADER, verify

SECRET = "whsec_test_current"
T = 1791619200
URL = "http://127.0.0.1:8788/lookup"
EXPECTED = {
    "signed_request_schema_valid",
    "unknown_phone_unmatched",
    "bad_signature_rejected",
    "stale_timestamp_rejected",
    "response_within_budget",
    "response_under_cap",
    "missing_signature_rejected",
    "tampered_body_rejected",
}
PUBLISHED = Path(__file__).resolve().parents[4] / "contracts" / "conformance" / "lookup"
REJECTING = {
    "bad_signature_rejected",
    "stale_timestamp_rejected",
    "missing_signature_rejected",
    "tampered_body_rejected",
}


@pytest.fixture
def example(monkeypatch) -> Poster:
    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", SECRET)
    monkeypatch.setattr(lookup_server.time, "time", lambda: T + 2)
    return local_poster(httpx.AsyncClient(transport=httpx.ASGITransport(lookup_server.app)))


def failed(report) -> set[str]:
    return {case.name for case in report.cases if not case.passed}


def test_packaged_cases_match_the_published_copy_byte_for_byte():
    packaged = {p.name: p.read_bytes() for p in CASES.iterdir() if p.name.endswith(".json")}
    published = {p.name: p.read_bytes() for p in PUBLISHED.glob("*.json")}
    assert packaged == published
    assert {name.removesuffix(".json") for name in packaged} == EXPECTED


def test_case_files_have_the_published_shape():
    cases = {path.stem: json.loads(path.read_text()) for path in sorted(PUBLISHED.glob("*.json"))}
    assert set(cases) == EXPECTED
    for stem, case in cases.items():
        assert case["name"] == stem
        assert set(case) == {"name", "description", "phone", "signature", "expect"}
        assert case["signature"] in ("valid", "invalid", "stale", "missing", "tampered")
        assert case["expect"]["body"] in ("lookup_response", "any", "unmatched")
        assert case["phone"].startswith("+9190000000")
    assert cases["unknown_phone_unmatched"]["phone"] == "+919000000099"
    assert cases["signed_request_schema_valid"]["phone"] == "+919000000001"


async def test_example_server_passes_every_case(example):
    report = await run_conformance(URL, SECRET, example, now=lambda: T)
    assert report.passed, [(c.name, c.detail) for c in report.cases]
    assert {case.name for case in report.cases} == EXPECTED
    schema = next(c for c in report.cases if c.name == "signed_request_schema_valid")
    assert schema.response is not None and schema.response.contact is not None
    assert schema.response.contact.external_id == "demo-1"


async def test_requests_are_signed_lookup_v1_bodies():
    seen: list[tuple[bytes, dict[str, str]]] = []

    async def post(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        seen.append((body, dict(headers)))
        return SafeResponse(200, b'{"found": false}')

    await run_conformance(URL, SECRET, post, now=lambda: T)
    assert len(seen) == 8
    ids = {headers["X-Kahiye-Request-Id"] for _, headers in seen}
    assert len(ids) == 8 and all(i.startswith("req_") and len(i) == 24 for i in ids)
    for body, headers in seen:
        parsed = json.loads(body)
        assert parsed["version"] == "2026-10-01"
        assert parsed["request_id"] == headers["X-Kahiye-Request-Id"]
        assert parsed["contact"]["phone"] == parsed["call"]["from"]
        assert headers["Content-Type"] == "application/json"
    by_case = dict(zip(sorted(EXPECTED), seen, strict=True))
    assert SIGNATURE_HEADER not in by_case["missing_signature_rejected"][1]
    tampered_body, tampered_headers = by_case["tampered_body_rejected"]
    assert not verify(tampered_headers[SIGNATURE_HEADER], tampered_body, SECRET, now=T)
    valid_body, valid_headers = by_case["signed_request_schema_valid"]
    assert verify(valid_headers[SIGNATURE_HEADER], valid_body, SECRET, now=T)


async def test_server_without_signature_check_fails_bad_signature_case():
    stub = FastAPI()

    @stub.post("/lookup")
    async def always(request: Request) -> JSONResponse:
        return JSONResponse({"found": False})

    post = local_poster(httpx.AsyncClient(transport=httpx.ASGITransport(stub)))
    report = await run_conformance(URL, SECRET, post, now=lambda: T)
    assert not report.passed
    assert failed(report) == REJECTING


async def test_rest_style_server_answering_404_passes(monkeypatch):
    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", SECRET)
    stub = FastAPI()

    @stub.post("/lookup")
    async def rest(request: Request) -> JSONResponse:
        body = await request.body()
        if not lookup_server.verified(request.headers.get(SIGNATURE_HEADER, ""), body, [SECRET], T):
            return JSONResponse({"error": "unauthorised"}, status_code=401)
        return JSONResponse({"error": "no such contact"}, status_code=404)

    post = local_poster(httpx.AsyncClient(transport=httpx.ASGITransport(stub)))
    report = await run_conformance(URL, SECRET, post, now=lambda: T)
    assert report.passed, [(c.name, c.detail) for c in report.cases]


async def test_server_ignoring_a_missing_header_or_the_body_fails(example, monkeypatch):
    original = lookup_server.verified

    def lenient(header: str, body: bytes, secrets: list[str], now: int) -> bool:
        return header == "" or original(header, b"", secrets, now) or original(header, body, secrets, now)

    monkeypatch.setattr(lookup_server, "verified", lenient)
    report = await run_conformance(URL, SECRET, example, now=lambda: T)
    assert failed(report) == {"missing_signature_rejected"}

    def body_blind(header: str, body: bytes, secrets: list[str], now: int) -> bool:
        return "t=" in header and "v1=" in header

    monkeypatch.setattr(lookup_server, "verified", body_blind)
    report = await run_conformance(URL, SECRET, example, now=lambda: T)
    assert {"tampered_body_rejected", "bad_signature_rejected"} <= failed(report)
    assert "missing_signature_rejected" not in failed(report)


async def test_unsafe_url_is_reported_once_up_front():
    async with httpx.AsyncClient() as http:
        post = safe_poster(SafeHttp(http))
        report = await run_conformance("http://127.0.0.1:8788/lookup", SECRET, post, now=lambda: T)
    assert not report.passed
    assert report.cases == []
    assert report.error == "unsafe URL: only https URLs are allowed"


async def test_server_matching_the_reserved_number_fails(example, monkeypatch):
    match = {"found": True, "contact": {"external_id": "demo-99", "name": "Demo Reserved"}}
    monkeypatch.setitem(lookup_server.DIRECTORY, "+919000000099", match)
    report = await run_conformance(URL, SECRET, example, now=lambda: T)
    assert failed(report) == {"unknown_phone_unmatched"}


async def test_slow_server_fails_the_budget_case(example):
    ticks = iter(float(n) for n in range(100))
    report = await run_conformance(URL, SECRET, example, now=lambda: T, clock=lambda: next(ticks) * 2.0)
    assert failed(report) == {"response_within_budget"}


async def test_oversize_or_invalid_bodies_fail():
    async def post(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        return SafeResponse(200, b"<html>ok</html>")

    report = await run_conformance(URL, SECRET, post, now=lambda: T)
    assert {"signed_request_schema_valid", "unknown_phone_unmatched"} <= failed(report)

    async def huge(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        return SafeResponse(200, b'{"found": false}' + b" " * 32_768, truncated=True)

    report = await run_conformance(URL, SECRET, huge, now=lambda: T)
    assert "response_under_cap" in failed(report)


async def test_a_poster_error_fails_the_case_without_raising():
    async def post(url: str, body: bytes, headers: Mapping[str, str]) -> SafeResponse:
        raise httpx.ConnectError("refused")

    report = await run_conformance(URL, SECRET, post, now=lambda: T)
    assert failed(report) == EXPECTED
    assert all("ConnectError" in case.detail for case in report.cases)
