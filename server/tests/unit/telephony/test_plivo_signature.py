import base64
import hashlib
import hmac

import pytest
from golden import golden_events
from plivo.utils import validate_v3_signature
from plivo.utils.signature_v3 import construct_get_url, construct_post_url, get_signature_v3
from plivo_forms import NONCE, PLIVO_TOKEN, answer_form, sign_post, sign_upgrade

from kahiye.telephony.plivo.signature import v3_signature, verify_v3

BASE = "https://voice.example.test"
ANSWER_URL = f"{BASE}/plivo/answer"
UPGRADE_PATH = "/ws/plivo/local/v1.TOKEN.MAC"
CALL_UUID = "00000000-0000-4000-8000-000000000001"
ANSWER = golden_events("answer")[0]["params"]
FALLBACK = golden_events("fallback")[0]


def oracle(method: str, url: str, params: dict[str, str]) -> str:
    base = construct_get_url(url, dict(params)) if method == "GET" else construct_post_url(url, dict(params))
    return get_signature_v3(PLIVO_TOKEN.encode(), base.decode(), NONCE.encode()).decode()


@pytest.mark.parametrize(
    "method, url, params",
    [
        pytest.param("POST", ANSWER_URL, ANSWER, id="golden-answer"),
        pytest.param("POST", f"{ANSWER_URL}?z=9&y=8", ANSWER, id="post-with-query"),
        pytest.param("POST", f"{ANSWER_URL}?z=9&y=8", {}, id="post-query-no-params"),
        pytest.param("POST", f"{BASE}/plivo/hangup", golden_events("hangup")[0]["params"], id="golden-hangup"),
        pytest.param(
            "POST",
            f"{BASE}/plivo/stream-status/v1.TOKEN.MAC",
            golden_events("stream_status")[0]["params"],
            id="golden-stream-status",
        ),
        pytest.param("GET", f"{BASE}/plivo/fallback?{FALLBACK['query']}", FALLBACK["params"], id="golden-fallback-get"),
        pytest.param("GET", f"{BASE}{UPGRADE_PATH}", {}, id="upgrade-https"),
        pytest.param("GET", f"wss://voice.example.test{UPGRADE_PATH}", {}, id="upgrade-wss"),
    ],
)
def test_v3_matches_the_sdk_oracle_for_every_golden_shape(method, url, params):
    signature = v3_signature(PLIVO_TOKEN, method, url, params, NONCE)
    assert signature == oracle(method, url, params)
    if url.startswith("https://"):
        assert validate_v3_signature(method, url, NONCE, PLIVO_TOKEN, signature, dict(params))


def test_v3_sorts_keys_case_sensitively():
    base = f"{ANSWER_URL}?B2a1.{NONCE}"
    expected = base64.b64encode(hmac.new(PLIVO_TOKEN.encode(), base.encode(), hashlib.sha256).digest()).decode()
    assert v3_signature(PLIVO_TOKEN, "POST", ANSWER_URL, {"a": "1", "B": "2"}, NONCE) == expected
    assert oracle("POST", ANSWER_URL, {"a": "1", "B": "2"}) == expected


def test_v3_accepts_any_of_several_signatures():
    form = answer_form(CALL_UUID)
    good = sign_post(ANSWER_URL, form)["x-plivo-signature-v3"]
    assert verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form, NONCE, f"bad,{good}")
    assert not verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form, NONCE, "bad,worse")


def test_v3_rejects_a_tampered_parameter():
    form = answer_form(CALL_UUID)
    headers = sign_post(ANSWER_URL, form)
    signed = (headers["x-plivo-signature-v3-nonce"], headers["x-plivo-signature-v3"])
    assert verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form, *signed)
    assert not verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form | {"From": "919000000003"}, *signed)
    assert not verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form | {"Extra": ""}, *signed)
    assert not verify_v3("other-token", "POST", ANSWER_URL, form, *signed)
    assert not verify_v3(PLIVO_TOKEN, "POST", f"{BASE}/plivo/hangup", form, *signed)


def test_v3_rejects_a_missing_nonce_or_header():
    form = answer_form(CALL_UUID)
    headers = sign_post(ANSWER_URL, form)
    for nonce, signatures in ((None, headers["x-plivo-signature-v3"]), ("", headers["x-plivo-signature-v3"])):
        assert not verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form, nonce, signatures)
    for signatures in (None, ""):
        assert not verify_v3(PLIVO_TOKEN, "POST", ANSWER_URL, form, NONCE, signatures)


def test_upgrade_signature_depends_on_the_scheme():
    headers = sign_upgrade(f"{BASE}{UPGRADE_PATH}")
    signed = (headers["x-plivo-signature-v3-nonce"], headers["x-plivo-signature-v3"])
    assert verify_v3(PLIVO_TOKEN, "GET", f"{BASE}{UPGRADE_PATH}", {}, *signed)
    assert not verify_v3(PLIVO_TOKEN, "GET", f"wss://voice.example.test{UPGRADE_PATH}", {}, *signed)
