import json
from pathlib import Path

import httpx
import pytest
import webhook_sink

from kahiye.core.signing import sign

VECTORS = json.loads((Path(__file__).parents[3] / "contracts" / "webhooks" / "signature-vectors.json").read_text())
EVENT = {
    "id": "evt_0123456789abcdef0123",
    "type": "call.escalated",
    "version": "2026-10-01",
    "occurred_at": "2026-10-10T08:00:00Z",
    "tenant_id": "00000000-0000-4000-8000-000000000010",
    "data": {},
}
T = 1791619200


@pytest.fixture
def sink(monkeypatch) -> httpx.AsyncClient:
    monkeypatch.setattr(webhook_sink, "seen", set())
    monkeypatch.setattr(webhook_sink.time, "time", lambda: T + 2)
    return httpx.AsyncClient(transport=httpx.ASGITransport(webhook_sink.app), base_url="http://127.0.0.1:8787")


async def post(sink: httpx.AsyncClient, body: bytes, header: str, path: str = "/sink") -> httpx.Response:
    headers = {"X-Kahiye-Signature": header, "X-Kahiye-Event-Id": EVENT["id"], "Content-Type": "application/json"}
    return await sink.post(path, content=body, headers=headers)


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
def test_sink_verifies_the_golden_vectors(vector):
    for secret in vector["secrets"]:
        assert webhook_sink.verified(vector["header"], vector["body"].encode(), [secret], vector["t"])
    assert not webhook_sink.verified(vector["header"], vector["body"].encode(), ["whsec_test_other"], vector["t"])


async def test_sink_verifies_the_golden_vectors_and_rejects_bad_signatures(sink, monkeypatch, capsys):
    monkeypatch.setenv("SINK_SIGNING_SECRET", "whsec_test_previous,whsec_test_current")
    body = json.dumps(EVENT).encode()
    header = sign(["whsec_test_current"], body, T)
    assert (await post(sink, body, header)).status_code == 200
    assert (await post(sink, body, header, "/")).status_code == 200
    first, duplicate = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert first == {
        "event_id": EVENT["id"],
        "verified": True,
        "received_at": first["received_at"],
        "type": "call.escalated",
        "attempt": "first",
        "occurred_at": EVENT["occurred_at"],
        "lag_ms": first["lag_ms"],
    }
    assert duplicate["attempt"] == "duplicate"
    for bad in (sign(["whsec_test_other"], body, T), sign(["whsec_test_current"], body, T - 400), "", "t=1,v1=00"):
        assert (await post(sink, body, bad)).status_code == 401
    assert (await post(sink, body + b" ", header)).status_code == 401
    assert [json.loads(line)["verified"] for line in capsys.readouterr().out.splitlines()] == [False] * 5
    monkeypatch.delenv("SINK_SIGNING_SECRET")
    assert (await post(sink, body, header)).status_code == 401
