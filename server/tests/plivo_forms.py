from collections.abc import Mapping
from typing import Any

from golden import golden_events
from plivo.utils.signature_v3 import construct_get_url, construct_post_url, get_signature_v3

PLIVO_TOKEN = "plivo-test-token"
NONCE = "12345678901234567890"
POST_HEADERS = {
    "user-agent": "PlivoProxy/1.0",
    "content-type": "application/x-www-form-urlencoded",
    "x-plivo-cloud": "v1",
}
SIP_CAUSES = {
    "Normal Hangup": "NORMAL_CLEARING",
    "Busy Line": "USER_BUSY",
    "No Answer": "NO_ANSWER",
    "Ring Timeout Reached": "NO_ANSWER",
    "Rejected": "CALL_REJECTED",
    "Concurrency Limit Breached": "NORMAL_TEMPORARY_FAILURE",
}
BUSY: dict[str, Any] = {"call_status": "busy", "cause_name": "Busy Line", "cause_code": "3010", "answered": False}
NO_ANSWER: dict[str, Any] = {
    "call_status": "no-answer",
    "cause_name": "No Answer",
    "cause_code": "3000",
    "answered": False,
}
RING_TIMEOUT: dict[str, Any] = {
    "call_status": "no-answer",
    "cause_name": "Ring Timeout Reached",
    "cause_code": "6010",
    "answered": False,
}
REJECTED: dict[str, Any] = {"call_status": "busy", "cause_name": "Rejected", "cause_code": "3020", "answered": False}
CONCURRENCY: dict[str, Any] = {
    "call_status": "failed",
    "cause_name": "Concurrency Limit Breached",
    "cause_code": "5030",
    "answered": False,
}


def answer_form(call_uuid: str, *, from_: str = "919000000002", to: str = "919000000001") -> dict[str, str]:
    form = golden_events("answer")[0]["params"]
    return form | {"CallUUID": call_uuid, "From": from_, "To": to, "CallerName": "+" + from_}


def outbound_answer_form(
    call_uuid: str, *, request_uuid: str | None = None, from_: str = "919000000001", to: str = "919000000002"
) -> dict[str, str]:
    form = next(e["params"] for e in golden_events("answer") if e["params"]["Direction"] == "outbound")
    ids = dict.fromkeys(("CallUUID", "ALegUUID", "ALegRequestUUID", "RequestUUID"), call_uuid)
    return form | ids | {"RequestUUID": request_uuid or call_uuid, "From": from_, "To": to}


def outbound_hangup_form(
    call_uuid: str,
    *,
    call_status: str = "completed",
    cause_name: str = "Normal Hangup",
    cause_code: str = "4000",
    request_uuid: str | None = None,
    answered: bool = True,
    **overrides: str,
) -> dict[str, str]:
    form = {
        "CallUUID": call_uuid,
        "RequestUUID": request_uuid or call_uuid,
        "Direction": "outbound",
        "Event": "Hangup",
        "From": "919000000001",
        "To": "919000000002",
        "CallStatus": call_status,
        "HangupCause": SIP_CAUSES.get(cause_name, "NORMAL_TEMPORARY_FAILURE"),
        "HangupCauseName": cause_name,
        "HangupCauseCode": cause_code,
        "HangupSource": "Callee" if answered else "Carrier",
        "StartTime": "2026-10-05 06:30:00",
        "AnswerTime": "2026-10-05 06:30:05" if answered else "",
        "EndTime": "2026-10-05 06:32:05" if answered else "2026-10-05 06:30:30",
        "Duration": "120" if answered else "0",
        "BillDuration": "120" if answered else "0",
    }
    return form | overrides


def _signed(base_url: bytes, token: str, nonce: str) -> dict[str, str]:
    signature = get_signature_v3(token.encode(), base_url.decode(), nonce.encode()).decode()
    return {
        "x-plivo-signature-v3": signature,
        "x-plivo-signature-v3-nonce": nonce,
        "x-plivo-signature-ma-v3": signature,
    }


def sign_post(url: str, params: Mapping[str, str], *, token: str = PLIVO_TOKEN, nonce: str = NONCE) -> dict[str, str]:
    return POST_HEADERS | _signed(construct_post_url(url, dict(params)), token, nonce)


def sign_upgrade(url: str, *, token: str = PLIVO_TOKEN) -> dict[str, str]:
    return _signed(construct_get_url(url, {}), token, NONCE)


def hangup_form(call_uuid: str, **overrides: str) -> dict[str, str]:
    return golden_events("hangup")[0]["params"] | {"CallUUID": call_uuid} | overrides


def stream_status_form(call_uuid: str, stream_id: str, **overrides: str) -> dict[str, str]:
    urls = {
        "ServiceURL": "wss://voice.example.test/ws/plivo/local/v1.TOKEN.MAC",
        "status_callback_url": "https://voice.example.test/plivo/stream-status/v1.TOKEN.MAC",
    }
    form = golden_events("stream_status")[0]["params"] | urls
    return form | {"CallUUID": call_uuid, "StreamID": stream_id} | overrides
