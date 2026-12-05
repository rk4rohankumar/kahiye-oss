import base64
import hashlib
import hmac

import pytest
from pydantic import SecretStr

from kahiye.core.phone import normalise_phone, phone_hmac, plivo_e164

KEY = SecretStr(base64.b64encode(bytes(range(32))).decode())
OTHER_KEY = SecretStr(base64.b64encode(bytes(range(1, 33))).decode())


@pytest.mark.parametrize(
    "value, e164",
    [
        ("919000000002", "+919000000002"),
        ("+919000000002", "+919000000002"),
        ("9000000002", "+919000000002"),
        ("+91 90000 00002", "+919000000002"),
        ("14155550123", "+14155550123"),
        ("+14155550123", "+14155550123"),
    ],
)
def test_plivo_forms_normalise_to_e164(value, e164):
    assert plivo_e164(value) == e164


@pytest.mark.parametrize(
    "value", ["", "anonymous", "restricted", "12", "+", "+0091", "00919000000002", "9190000000000000", None]
)
def test_unusable_from_values_normalise_to_none(value):
    assert plivo_e164(value) is None


def test_phone_hmac_is_hmac_sha256_of_the_e164_under_the_decoded_key():
    digest = phone_hmac(KEY, "+919000000002")
    assert digest == hmac.new(bytes(range(32)), b"+919000000002", hashlib.sha256).digest()
    assert len(digest) == 32
    assert digest != hashlib.sha256(b"+919000000002").digest()


def test_phone_hmac_differs_per_key_and_per_number():
    assert phone_hmac(KEY, "+919000000002") != phone_hmac(OTHER_KEY, "+919000000002")
    assert phone_hmac(KEY, "+919000000002") != phone_hmac(KEY, "+919000000003")


@pytest.mark.parametrize(
    "value, e164",
    [
        ("9000000001", "+919000000001"),
        ("90000 00001", "+919000000001"),
        (" 90000-00001 ", "+919000000001"),
        ("09000000012", "+919000000012"),
        ("919000000012", "+919000000012"),
        ("+91 90000 00012", "+919000000012"),
        ("(+91) 90000-00012", "+919000000012"),
    ],
)
def test_spreadsheet_forms_normalise_to_e164(value, e164):
    assert normalise_phone(value) == e164


@pytest.mark.parametrize(
    "value",
    [
        "",
        "  ",
        "9.19E+11",
        "9.19e11",
        "919000000001.0",
        "abc",
        "12",
        "+",
        "90000x00001",
        "19000000001",
        "0919000000001",
        "9190000000012",
    ],
)
def test_unusable_spreadsheet_values_normalise_to_none(value):
    assert normalise_phone(value) is None
