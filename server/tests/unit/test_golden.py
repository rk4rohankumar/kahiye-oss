import json
import re

from golden import GOLDEN_DIR, golden_events

FIXTURE_NUMBERS = {"919000000001", "919000000002", "919000000003"}


def golden_lines() -> list[str]:
    return (GOLDEN_DIR / "events.scrubbed.jsonl").read_text().splitlines()


def test_golden_holds_only_fixture_numbers():
    runs = re.findall(r"(?<![\d.])\+?91\d{8,}", "\n".join(golden_lines()))
    found = {run.removeprefix("+") for run in runs}
    assert found and found <= FIXTURE_NUMBERS


def test_golden_signatures_are_redacted():
    values = [
        value
        for line in golden_lines()
        for name, value in json.loads(line).get("headers", {}).items()
        if name.startswith("x-plivo-signature")
    ]
    assert values and set(values) == {"REDACTED"}


def test_golden_has_every_kind_the_fixture_replays():
    counts = {kind: len(golden_events(kind)) for kind in ("answer", "hangup", "stream_status", "ws_start", "ws_in")}
    assert counts == {"answer": 22, "hangup": 21, "stream_status": 61, "ws_start": 17, "ws_in": 1734}


def test_golden_start_event_has_the_captured_shape():
    first = golden_events("ws_start")[0]
    message = json.loads(first["raw"])
    assert (message["sequenceNumber"], message["event"]) == (0, "start")
    assert set(message["start"]) == {"callId", "streamId", "accountId", "tracks", "mediaFormat"}
    assert message["start"]["callId"] == first["call_uuid"]
    assert message["start"]["mediaFormat"] == {"encoding": "audio/x-mulaw", "sampleRate": 8000}
