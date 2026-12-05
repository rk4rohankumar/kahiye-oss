import json
import logging
import logging.config
import sys

import pytest
import structlog
from loguru import logger as loguru_logger

from kahiye.core.logging import LOG_CONFIG, configure_logging, mask_number, mask_phone_numbers


def test_phone_numbers_are_masked_in_event_and_values():
    event = {
        "event": "dialing +919000000001",
        "to": "+919000000002",
        "from": "919000000002",
        "path": "/plivo/answer?From=919000000002&CallUUID=1",
        "attempt": 2,
        "note": "no number here",
    }
    assert mask_phone_numbers(None, "info", event) == {
        "event": "dialing +91XXXXXX0001",
        "to": "+91XXXXXX0002",
        "from": "+91XXXXXX0002",
        "path": "/plivo/answer?From=+91XXXXXX0002&CallUUID=1",
        "attempt": 2,
        "note": "no number here",
    }


def test_configure_logging_writes_json_lines(capsys):
    configure_logging("test")
    structlog.get_logger().info("call_started", to="+919000000001")
    line = json.loads(capsys.readouterr().out)
    assert line["event"] == "call_started"
    assert line["level"] == "info"
    assert line["to"] == "+91XXXXXX0001"
    assert "timestamp" in line


def test_debug_is_dropped_outside_dev_and_test(capsys):
    configure_logging("prod")
    structlog.get_logger().debug("noisy")
    structlog.get_logger().info("kept")
    assert [json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()] == ["kept"]


def test_uvicorn_lines_are_json_with_numbers_masked():
    formatter = LOG_CONFIG["formatters"]["json"]["()"]()
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", "/plivo/answer?From=919000000002", "1.1", 200),
        None,
    )
    line = json.loads(formatter.format(record))
    assert line["event"] == '127.0.0.1:50000 - "GET /plivo/answer?From=+91XXXXXX0002 HTTP/1.1" 200'
    assert line["level"] == "info"
    assert "timestamp" in line


def test_uvicorn_exception_lines_keep_the_traceback_with_numbers_masked():
    formatter = LOG_CONFIG["formatters"]["json"]["()"]()
    try:
        raise ValueError("bad caller 919000000001")
    except ValueError:
        record = logging.LogRecord(
            "uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", (), sys.exc_info()
        )
    out = formatter.format(record)
    line = json.loads(out)
    assert line["event"] == "Exception in ASGI application"
    assert line["level"] == "error"
    assert "exc_info" not in line
    assert line["exception"].startswith("Traceback (most recent call last):")
    assert line["exception"].endswith("ValueError: bad caller +91XXXXXX0001")
    assert "919000000001" not in out


def test_log_exception_keeps_the_traceback_with_numbers_masked(capsys):
    configure_logging("test")
    try:
        raise ValueError("lookup failed for +919000000001")
    except ValueError:
        structlog.get_logger().exception("lookup_failed")
    out = capsys.readouterr().out
    line = json.loads(out)
    assert line["event"] == "lookup_failed"
    assert line["level"] == "error"
    assert "exc_info" not in line
    assert line["exception"].startswith("Traceback (most recent call last):")
    assert line["exception"].endswith("ValueError: lookup failed for +91XXXXXX0001")
    assert "919000000001" not in out


def test_mask_recurses_into_dicts_lists_and_tuples(capsys):
    configure_logging("test")
    structlog.get_logger().info(
        "x", payload={"From": "919000000001", "nested": {"note": "call +919000000003"}}, items=["+919000000002"]
    )
    out = capsys.readouterr().out
    assert json.loads(out)["payload"] == {"From": "+91XXXXXX0001", "nested": {"note": "call +91XXXXXX0003"}}
    assert json.loads(out)["items"] == ["+91XXXXXX0002"]
    assert mask_phone_numbers(None, "info", {"pair": ("919000000001", 2)}) == {"pair": ("+91XXXXXX0001", 2)}
    assert "900000000" not in out


@pytest.mark.parametrize(
    "text, masked",
    [
        ("+14155550123", "+1XXXXXX0123"),
        ("+6590000004", "+65XXXXXX0004"),
        ("+971500000005", "+971XXXXXX0005"),
        ("+91 90000 00001", "+91XXXXXX0001"),
        ("dial 919000000003 now", "dial +91XXXXXX0003 now"),
    ],
)
def test_mask_covers_foreign_and_spaced_numbers(text, masked):
    assert mask_phone_numbers(None, "info", {"event": text}) == {"event": masked}


def test_plivo_form_keys_are_masked_whatever_their_format():
    form = {"From": "14155550123", "To": "919000000001", "CallerName": "+919000000002", "CallUUID": "abc"}
    assert mask_phone_numbers(None, "info", {"form": form, "fallback_e164": "+6590000004"}) == {
        "form": {"From": "+1XXXXXX0123", "To": "+91XXXXXX0001", "CallerName": "+91XXXXXX0002", "CallUUID": "abc"},
        "fallback_e164": "+65XXXXXX0004",
    }
    assert mask_number("anonymous") == "XXXXXX"
    assert mask_number("+0012345") == "XXXXXX2345"


@pytest.mark.parametrize(
    "text",
    [
        "1790500516028",
        "00000000-0000-4000-8000-000000000001",
        "00000000-0000-4000-8000-919000000001",
        "9190000000012345",
        "+9190000000012345",
        "ts=1790500516028&seq=9190000000012345",
    ],
)
def test_non_phone_digits_are_left_alone(text):
    assert mask_phone_numbers(None, "info", {"event": text}) == {"event": text}


def test_pipecat_debug_lines_never_reach_stdout(capsys):
    seen: list[str] = []
    loguru_logger.add(seen.append)
    configure_logging("dev")
    loguru_logger.debug("Generating TTS [haan]")
    loguru_logger.info("from 919000000002")
    captured = capsys.readouterr()
    [line] = captured.out.splitlines()
    assert json.loads(line) | {"timestamp": None} == {
        "event": "from +91XXXXXX0002",
        "logger": "pipecat",
        "level": "info",
        "timestamp": None,
    }
    assert seen == []


def test_pipecat_bracketed_text_is_redacted_at_every_level(capsys):
    configure_logging("prod")
    loguru_logger.warning("SarvamTTSService#0: service is no longer usable, not speaking [haan ji, main sun rahi hoon]")
    loguru_logger.error("SarvamTTSService#0: exception processing TTSTextFrame#3(text: [call 919000000002]): boom")
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    assert [(line["level"], line["event"]) for line in lines] == [
        ("warning", "SarvamTTSService#0: service is no longer usable, not speaking [...]"),
        ("error", "SarvamTTSService#0: exception processing TTSTextFrame#3(text: [...]): boom"),
    ]
    assert "haan" not in out and "9000000002" not in out


@pytest.mark.parametrize("name", ["procrastinate", "alembic"])
def test_job_and_migration_loggers_write_masked_json(name, capsys):
    logging.config.dictConfig(LOG_CONFIG)
    logging.getLogger(name).info("call %s", "919000000002")
    line = json.loads(capsys.readouterr().out)
    assert (line["event"], line["level"]) == ("call +91XXXXXX0002", "info")


def test_logging_state_is_reset_after_every_test():
    assert not structlog.is_configured()
    assert [logging.getLogger(name).handlers for name in LOG_CONFIG["loggers"]] == [[], [], [], []]


def test_access_lines_never_carry_the_offer_token():
    logging.config.dictConfig(LOG_CONFIG)
    access = logging.getLogger("uvicorn.access")
    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Keep()
    access.addHandler(handler)
    try:
        args = ("127.0.0.1:50000", "POST", "/webrtc/local/offer?token=v1.secret-part&x=1", "1.1", 200)
        access.info('%s - "%s %s HTTP/%s" %d', *args)
    finally:
        access.removeHandler(handler)
    assert [r.getMessage() for r in records] == [
        '127.0.0.1:50000 - "POST /webrtc/local/offer?token=[redacted]&x=1 HTTP/1.1" 200'
    ]


@pytest.mark.parametrize(
    ("path", "redacted"),
    [
        ("/plivo/answer/outbound/v1.secret-part", "/plivo/answer/outbound/[redacted]"),
        ("/plivo/hangup/v1.secret-part", "/plivo/hangup/[redacted]"),
        ("/plivo/stream-status/v1.secret-part", "/plivo/stream-status/[redacted]"),
        ("/plivo/transfer-xml/v1.secret-part?x=1", "/plivo/transfer-xml/[redacted]?x=1"),
        ("/plivo/media/v1.secret-part", "/plivo/media/[redacted]"),
        ("/ws/plivo/local/v1.secret-part", "/ws/plivo/local/[redacted]"),
        ("/plivo/answer", "/plivo/answer"),
    ],
)
def test_access_lines_never_carry_plivo_path_tokens(path, redacted):
    logging.config.dictConfig(LOG_CONFIG)
    access = logging.getLogger("uvicorn.access")
    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Keep()
    access.addHandler(handler)
    try:
        access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:50000", "POST", path, "1.1", 200)
    finally:
        access.removeHandler(handler)
    assert [r.getMessage() for r in records] == [f'127.0.0.1:50000 - "POST {redacted} HTTP/1.1" 200']


def test_websocket_accept_lines_never_carry_the_media_token(capsys):
    logging.config.dictConfig(LOG_CONFIG)
    accepted = '%s - "WebSocket %s" [accepted]'
    logging.getLogger("uvicorn.error").info(accepted, "127.0.0.1:1", "/ws/plivo/local/v1.secret")
    out = capsys.readouterr().out
    assert "v1.secret" not in out and "/ws/plivo/local/[redacted]" in out
