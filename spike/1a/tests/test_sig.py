from plivo.utils.signature_v3 import construct_post_url, get_signature_v3

from spike1a import sig

TOKEN = "test-auth-token"
URL = "https://spike-test.ngrok-free.app/plivo/answer"
PARAMS = {"CallUUID": "c-1", "From": "919000000082", "To": "919000000081", "Direction": "inbound"}


def plivo_signature(url: str, params: dict, nonce: str = "12345") -> dict:
    base = construct_post_url(url, dict(params)).decode()
    return {"X-Plivo-Signature-V3": get_signature_v3(TOKEN, base, nonce).decode(), "X-Plivo-Signature-V3-Nonce": nonce}


def test_public_url_rebuilds_what_plivo_called():
    assert sig.public_url("https://h.app/", "/plivo/answer", "") == "https://h.app/plivo/answer"
    assert sig.public_url("https://h.app", "/plivo/answer", "a=1") == "https://h.app/plivo/answer?a=1"


def test_valid_signature_on_the_public_url():
    assert sig.is_valid("POST", URL, plivo_signature(URL, PARAMS), TOKEN, PARAMS)


def test_header_names_are_case_insensitive_and_lists_accepted():
    headers = {k.lower(): v for k, v in plivo_signature(URL, PARAMS).items()}
    headers["x-plivo-signature-v3"] = "c29tZW90aGVy," + headers["x-plivo-signature-v3"]
    assert sig.is_valid("post", URL, headers, TOKEN, PARAMS)


def test_tampered_param_local_url_and_missing_headers_are_invalid():
    headers = plivo_signature(URL, PARAMS)
    assert not sig.is_valid("POST", URL, headers, TOKEN, {**PARAMS, "From": "910000000000"})
    assert not sig.is_valid("POST", "http://localhost:8101/plivo/answer", headers, TOKEN, PARAMS)
    assert not sig.is_valid("POST", URL, {}, TOKEN, PARAMS)
