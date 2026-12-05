import base64
import hashlib
import hmac
import re

import phonenumbers
from pydantic import SecretStr

SEPARATORS = re.compile(r"[\s\-()]")
SPREADSHEET_FORM = re.compile(r"^\+?[0-9]+$")


def _e164(text: str, region: str, *, trunk_zero: bool = False) -> str | None:
    try:
        if text.startswith("+"):
            number = phonenumbers.parse(text)
        elif len(text) == 10 or (trunk_zero and len(text) == 11 and text.startswith("0")):
            number = phonenumbers.parse(text, region)
        else:
            number = phonenumbers.parse("+" + text)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def plivo_e164(value: str | None) -> str | None:
    if not value or not (value.startswith("+") or value.isdigit()):
        return None
    return _e164(value, "IN")


def normalise_phone(raw: str, region: str = "IN") -> str | None:
    text = SEPARATORS.sub("", raw)
    if not SPREADSHEET_FORM.match(text):
        return None
    if text.startswith("+") or len(text) == 10 or (len(text) == 11 and text.startswith("0")):
        return _e164(text, region, trunk_zero=True)
    country = str(phonenumbers.country_code_for_region(region))
    if len(text) == len(country) + 10 and text.startswith(country):
        return _e164("+" + text, region)
    return None


def phone_hmac(key: SecretStr, e164: str) -> bytes:
    return hmac.new(base64.b64decode(key.get_secret_value()), e164.encode("ascii"), hashlib.sha256).digest()
