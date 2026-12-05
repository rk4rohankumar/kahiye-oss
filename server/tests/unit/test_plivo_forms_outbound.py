import httpx
import pytest
from golden import golden_events
from plivo_forms import (
    BUSY,
    CONCURRENCY,
    NO_ANSWER,
    REJECTED,
    RING_TIMEOUT,
    outbound_answer_form,
    outbound_hangup_form,
    sign_post,
)

from kahiye.telephony.base import WebhookRequest
from kahiye.telephony.plivo.adapter import PlivoAdapter

CALL_UUID = "00000000-0000-4000-8000-000000000001"
REQUEST_UUID = "22222222-2222-4222-8222-222222222201"
HANGUP_URL = "https://voice.example.test/plivo/hangup/v1.TOKEN.MAC"


def e7_answer() -> dict[str, str]:
    return next(e["params"] for e in golden_events("answer") if e["params"]["Direction"] == "outbound")


def test_outbound_answer_form_matches_the_e7_capture():
    form = outbound_answer_form(CALL_UUID)
    assert set(form) == set(e7_answer())
    assert "CallerName" not in form
    assert (form["Direction"], form["CallStatus"], form["From"], form["To"]) == (
        "outbound",
        "in-progress",
        "919000000001",
        "919000000002",
    )
    assert {form[key] for key in ("CallUUID", "ALegUUID", "ALegRequestUUID", "RequestUUID")} == {CALL_UUID}
    other = outbound_answer_form(CALL_UUID, request_uuid=REQUEST_UUID, to="919000000003")
    assert (other["CallUUID"], other["RequestUUID"], other["To"]) == (CALL_UUID, REQUEST_UUID, "919000000003")


@pytest.mark.parametrize(
    "outcome, reason, carrier_error",
    [
        (BUSY, "busy", None),
        (NO_ANSWER, "no_answer", None),
        (RING_TIMEOUT, "no_answer", None),
        (REJECTED, "callee_rejected", None),
        (CONCURRENCY, None, "concurrency"),
        ({}, None, None),
    ],
)
async def test_outbound_hangup_forms_cover_each_outcome(outcome, reason, carrier_error):
    form = outbound_hangup_form(CALL_UUID, request_uuid=REQUEST_UUID, **outcome)
    request = WebhookRequest("POST", HANGUP_URL, sign_post(HANGUP_URL, form), form)
    async with httpx.AsyncClient() as http:
        event = PlivoAdapter(http).parse_status(request)
    assert (event.not_connected_reason, event.carrier_error) == (reason, carrier_error)
    assert (event.carrier_call_id, event.request_uuid, event.to_e164) == (CALL_UUID, REQUEST_UUID, "+919000000002")
    assert (event.answered_at is None) == (outcome != {})
    assert event.billable_seconds == (0 if outcome else 120)


def test_outbound_hangup_form_defaults_and_overrides():
    form = outbound_hangup_form(CALL_UUID, Duration="7")
    assert (form["RequestUUID"], form["Direction"], form["HangupCause"], form["Duration"]) == (
        CALL_UUID,
        "outbound",
        "NORMAL_CLEARING",
        "7",
    )
