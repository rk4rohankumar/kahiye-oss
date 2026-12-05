import base64
import json

from spike1a.scrub import Scrubber

REAL = ["+919000000081", "+919000000082"]
ACCOUNT = "MAABCDEFGHIJKLMNOPQR"


def scrubber() -> Scrubber:
    return Scrubber(REAL, [ACCOUNT])


def test_every_number_format_is_replaced_consistently():
    s = scrubber()
    out = s.event({"params": {"From": "919000000082", "To": "+919000000081", "q": "to=%2B919000000081", "ten": "9000000082"}})
    text = json.dumps(out)
    for real in ("9000000082", "9000000081"):
        assert real not in text
    assert out["params"]["To"] == "+919000000001"
    assert out["params"]["From"] == "919000000002"
    assert out["params"]["q"] == "to=%2B919000000001"
    assert out["params"]["ten"] == "9000000002"


def test_json_inside_strings_is_scrubbed_and_media_becomes_silence():
    voice = base64.b64encode(bytes(range(160))).decode()
    raw = json.dumps({"event": "media", "streamId": "s1", "media": {"payload": voice, "track": "inbound"},
                      "extra_headers": "caller=919000000082"})
    out = scrubber().event({"kind": "ws_in", "raw": raw})
    parsed = json.loads(out["raw"])
    assert base64.b64decode(parsed["media"]["payload"]) == b"\xff" * 160
    assert parsed["media"]["track"] == "inbound"
    assert "9000000082" not in out["raw"]


def test_account_id_and_signature_headers_are_redacted():
    start = json.dumps({"event": "start", "start": {"accountId": ACCOUNT, "callId": "c1", "streamId": "s1"}})
    out = scrubber().event({
        "raw": start,
        "headers": {
            "X-Plivo-Signature-V3": "abc",
            "x-plivo-signature-ma-v3": "def",
            "x-plivo-signature-v3-nonce": "1",
            "X-Plivo-Signature-V2": "ghi",
            "x-plivo-signature-ma-v2": "jkl",
            "x-plivo-signature-v2-nonce": "2",
            "X-Plivo-Signature": "v1val",
        },
    })
    assert json.loads(out["raw"])["start"]["accountId"] == "MA" + "X" * 18
    assert set(out["headers"].values()) == {"REDACTED"}


def test_numeric_plivo_account_id_in_the_ws_start_is_replaced():
    # The real WebSocket start message carries Plivo's numeric account id, not the MA auth id.
    start = json.dumps({"event": "start", "start": {"accountId": "10230557", "callId": "c1", "streamId": "s1"}})
    out = scrubber().event({"kind": "ws_start", "raw": start})
    assert json.loads(out["raw"])["start"]["accountId"] == "00000000"
    assert "10230557" not in json.dumps(out)


def test_local_path_prefixes_are_stripped():
    s = Scrubber(REAL, [ACCOUNT], local_prefixes=["/Users/someone/work/spike/1a/"])
    out = s.event({"kind": "recording", "path": "/Users/someone/work/spike/1a/captures/recordings/c1.wav"})
    assert out["path"] == "captures/recordings/c1.wav"


def test_non_json_strings_and_other_types_pass_through():
    out = scrubber().event({"n": 5, "ok": True, "none": None, "s": "{not json", "list": ["919000000082"]})
    assert out == {"n": 5, "ok": True, "none": None, "s": "{not json", "list": ["919000000002"]}


def test_trim_media_keeps_control_events_and_caps_frames_per_call():
    from spike1a.scrub import trim_media

    def media(call):
        return {"kind": "ws_in", "call_uuid": call, "raw": json.dumps({"event": "media", "media": {"payload": ""}})}

    events = [{"kind": "answer", "call_uuid": "a"}, {"kind": "ws_in", "call_uuid": "a", "raw": '{"event":"start"}'}]
    events += [media("a") for _ in range(5)] + [media("b") for _ in range(3)]
    events += [{"kind": "ws_in", "call_uuid": "a", "raw": '{"event":"stop"}'}, {"kind": "hangup", "call_uuid": "a"}]
    out = trim_media(events, 2)
    assert [e["kind"] for e in out].count("ws_in") == 1 + 2 + 2 + 1
    assert out[0]["kind"] == "answer" and out[-1]["kind"] == "hangup"
    assert out[-2]["raw"] == '{"event":"stop"}'


def test_find_leaks_clean_scrubbed_event_passes():
    from spike1a.scrub import find_leaks

    silence = base64.b64encode(b"\xff" * 10).decode()
    event = {
        "raw": json.dumps({"event": "media", "media": {"payload": silence}}),
        "headers": {"x-plivo-signature-v3": "REDACTED", "x-plivo-signature-ma-v3": "REDACTED"},
        "params": {"To": "+919000000001", "From": "919000000002"},
    }
    assert find_leaks([event], REAL, [ACCOUNT]) == []


def test_find_leaks_reports_a_leaked_real_number():
    from spike1a.scrub import find_leaks

    problems = find_leaks([{"params": {"From": "919000000082"}}], REAL, [ACCOUNT])
    assert problems


def test_find_leaks_reports_a_leaked_account_id():
    from spike1a.scrub import find_leaks

    problems = find_leaks([{"raw": json.dumps({"start": {"accountId": ACCOUNT}})}], REAL, [ACCOUNT])
    assert problems and any(ACCOUNT in p for p in problems)


def test_find_leaks_reports_forbidden_text_case_insensitively():
    from spike1a.scrub import find_leaks

    problems = find_leaks([{"note": "Secret Codename"}], REAL, [ACCOUNT], forbidden=("secret codename",))
    assert problems


def test_find_leaks_reports_an_unredacted_signature_header():
    from spike1a.scrub import find_leaks

    problems = find_leaks([{"headers": {"x-plivo-signature-v2": "abc123"}}], REAL, [ACCOUNT])
    assert problems


def test_find_leaks_reports_a_non_silent_media_payload():
    from spike1a.scrub import find_leaks

    voice = base64.b64encode(b"\x01\x02\x03").decode()
    event = {"raw": json.dumps({"event": "media", "media": {"payload": voice}})}
    problems = find_leaks([event], REAL, [ACCOUNT])
    assert problems
