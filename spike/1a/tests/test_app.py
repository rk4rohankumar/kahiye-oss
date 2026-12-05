import json
import time

import pytest
from fastapi.testclient import TestClient

from spike1a.app import create_app
from spike1a.state import ModeStore

FORM = {"content-type": "application/x-www-form-urlencoded"}
INBOUND = "CallUUID=c-1&From=919000000082&To=919000000081&Direction=inbound&CallStatus=ringing"


@pytest.fixture
def calls():
    return []


@pytest.fixture
def modes(tmp_path):
    return ModeStore(tmp_path / "state" / "mode.json")


@pytest.fixture
def client(settings, capture, modes, calls):
    async def fake_run_call(websocket, start, call_uuid, behaviour):
        calls.append((start, call_uuid, behaviour))
        async for _ in websocket.iter_text():
            pass

    return TestClient(create_app(settings, capture, modes, fake_run_call))


def test_answer_streams_to_the_call_socket_and_records_the_webhook(client, capture):
    r = client.post("/plivo/answer", content=INBOUND, headers=FORM)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert "wss://spike-test.ngrok-free.app/ws/c-1</Stream>" in r.text
    assert "<Redirect" not in r.text
    answer = next(e for e in capture.read() if e["kind"] == "answer")
    assert answer["params"]["From"] == "919000000082" and answer["call_uuid"] == "c-1"
    assert answer["sig_valid"] is False
    assert answer["body_kind"] == "form"


def test_answer_with_minimal_params_still_returns_valid_xml(client):
    r = client.post("/plivo/answer", content="", headers=FORM)
    assert r.status_code == 200
    assert "/ws/unknown</Stream>" in r.text


def test_answer_modes(client, modes):
    modes.set(answer="http503")
    assert client.post("/plivo/answer", content=INBOUND, headers=FORM).status_code == 503
    modes.set(answer="delay", delay_s=0.3)
    started = time.monotonic()
    assert client.post("/plivo/answer", content=INBOUND, headers=FORM).status_code == 200
    assert time.monotonic() - started >= 0.3
    modes.set(answer="stream_redirect")
    assert '<Redirect method="POST">https://spike-test.ngrok-free.app/plivo/after-stream</Redirect>' in client.post(
        "/plivo/answer", content=INBOUND, headers=FORM).text
    modes.set(answer="badws_redirect")
    text = client.post("/plivo/answer", content=INBOUND, headers=FORM).text
    assert "/ws-missing/c-1</Stream>" in text and "<Redirect" in text


def test_stream_status_accepts_form_and_json(client, capture):
    assert client.post("/plivo/stream-status", content="Event=started&CallUUID=c-1", headers=FORM).status_code == 200
    assert client.post("/plivo/stream-status", json={"Event": "failed", "CallUUID": "c-1", "StatusReason": "connection_failed"}).status_code == 200
    kinds = [(e["body_kind"], e["params"]["Event"]) for e in capture.read() if e["kind"] == "stream_status"]
    assert kinds == [("form", "started"), ("json", "failed")]


def test_json_stream_status_body_is_captured_byte_exact_in_raw_body(client, capture):
    body = {"Event": "failed", "CallUUID": "c-1", "StatusReason": "connection_failed", "nested": {"a": 1, "b": [1, 2]}}
    raw_bytes = json.dumps(body).encode("utf-8")
    r = client.post("/plivo/stream-status", content=raw_bytes, headers={"content-type": "application/json"})
    assert r.status_code == 200
    event = next(e for e in capture.read() if e["kind"] == "stream_status")
    assert event["raw_body"].encode("utf-8") == raw_bytes
    assert event["params"]["CallUUID"] == "c-1"


def test_form_answer_body_is_captured_byte_exact_in_raw_body(client, capture):
    r = client.post("/plivo/answer", content=INBOUND, headers=FORM)
    assert r.status_code == 200
    answer = next(e for e in capture.read() if e["kind"] == "answer")
    assert answer["raw_body"] == INBOUND


def test_get_hook_raw_body_is_the_query_string(client, capture):
    r = client.get("/plivo/fallback?CallUUID=c-1&Foo=bar")
    assert r.status_code == 200
    event = next(e for e in capture.read() if e["kind"] == "fallback")
    assert event["raw_body"] == "CallUUID=c-1&Foo=bar"


def test_after_stream_fallback_and_transfer_documents(client):
    assert "<Speak>After stream reached. Goodbye.</Speak>" in client.post("/plivo/after-stream", content="", headers=FORM).text
    assert "<Speak>Fallback reached. Goodbye.</Speak>" in client.get("/plivo/fallback").text
    assert '<Dial callerId="919000000081"><Number>919000000083</Number></Dial>' in client.get("/plivo/transfer.xml").text


def test_media_socket_reads_start_then_hands_over(client, capture, modes, calls):
    modes.set(ws="close_after", ws_after_s=5)
    start = {"event": "start", "sequenceNumber": 1, "start": {"callId": "c-1", "streamId": "s-1", "accountId": "MA1"}}
    with client.websocket_connect("/ws/c-1") as ws:
        ws.send_text(json.dumps(start))
        ws.send_text(json.dumps({"event": "media", "media": {"payload": ""}}))
    assert calls == [(start["start"], "c-1", ("close_after", 5.0))]
    ws_start = next(e for e in capture.read() if e["kind"] == "ws_start")
    assert json.loads(ws_start["raw"]) == start


def test_kill_after_ws_mode_resets_to_normal_before_running_the_call_so_it_is_one_shot(client, modes, calls):
    modes.set(ws="kill_after", ws_after_s=5)
    start = {"event": "start", "sequenceNumber": 1, "start": {"callId": "c-1", "streamId": "s-1"}}
    with client.websocket_connect("/ws/c-1") as ws:
        ws.send_text(json.dumps(start))
        ws.send_text(json.dumps({"event": "media", "media": {"payload": ""}}))
    assert calls == [(start["start"], "c-1", ("kill_after", 5.0))]
    assert modes.get()["ws"] == "normal"
