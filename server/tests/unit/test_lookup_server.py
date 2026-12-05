import json
from pathlib import Path

import lookup_server
import pytest
from fastapi.testclient import TestClient

from kahiye.contracts.lookup import LookupResponse
from kahiye.core.signing import sign

SECRET = "whsec_test_current"
T = 1791619200


@pytest.fixture
def client(monkeypatch) -> TestClient:
    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", f"whsec_test_previous,{SECRET}")
    monkeypatch.setattr(lookup_server.time, "time", lambda: T + 2)
    return TestClient(lookup_server.app)


def ask(client: TestClient, phone: str, t: int = T, secret: str = SECRET):
    body = json.dumps({"version": "2026-10-01", "contact": {"phone": phone}}).encode()
    headers = {"X-Kahiye-Signature": sign([secret], body, t), "Content-Type": "application/json"}
    return client.post("/lookup", content=body, headers=headers)


def test_example_server_rejects_stale_timestamps(client):
    assert ask(client, "+919000000001", t=T - 301).status_code == 401
    assert ask(client, "+919000000001", t=T + 303).status_code == 401
    assert ask(client, "+919000000001", t=T - 298).status_code == 200


def test_example_server_rejects_bad_or_missing_signatures(client):
    assert ask(client, "+919000000001", secret="whsec_test_other").status_code == 401
    assert client.post("/lookup", content=b"{}").status_code == 401


def test_example_directory(client):
    responses = {
        phone: LookupResponse.model_validate(ask(client, phone).json())
        for phone in ("+919000000001", "+919000000002", "+919000000003", "+919000000004", "+919000000099")
    }
    one = responses["+919000000001"].contact
    assert one is not None and (one.external_id, one.name, one.attributes) == (
        "demo-1",
        "Demo One",
        {"segment": "premium"},
    )
    assert [c.external_id for c in responses["+919000000002"].candidates or []] == ["demo-2a", "demo-2b"]
    for phone, agent in (("+919000000003", "screener"), ("+919000000004", "no_such_agent")):
        routing = responses[phone].routing
        assert routing is not None and routing.agent == agent
    assert responses["+919000000099"] == LookupResponse(found=False)
    assert ask(client, "+919000000001", secret="whsec_test_previous").status_code == 200


def test_example_server_stays_small():
    assert len(Path(lookup_server.__file__).read_text().splitlines()) <= 100
