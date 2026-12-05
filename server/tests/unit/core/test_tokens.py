import base64
import hashlib
import hmac
from uuid import UUID

import pytest

from kahiye.contracts import CallTokenClaims, TokenPurpose
from kahiye.core.settings import Settings
from kahiye.core.tokens import (
    MEDIA_TTL_S,
    TokenError,
    TokenExpired,
    TokenInvalid,
    callback_ttl_s,
    mint_token,
    verify_token,
)

CALL_ID = UUID("00000000-0000-4000-8000-000000000001")
OTHER_CALL_ID = UUID("00000000-0000-4000-8000-000000000002")
TENANT_ID = UUID("0199a6f0-0000-7000-8000-000000000010")
NOW = 1790500516.5


def key(start: int) -> str:
    return base64.b64encode(bytes(range(start, start + 32))).decode()


def token_settings(keys: dict[int, str], active: int = 1) -> Settings:
    numbered = {f"kahiye_token_key_{kid}": value for kid, value in keys.items()}
    return Settings.model_validate({"env": "test", "token_active_kid": active} | numbered)


SETTINGS = token_settings({1: key(0)})


def mint(
    settings: Settings = SETTINGS, *, call_id: UUID = CALL_ID, purpose: TokenPurpose = "media", ttl_s: int = 60
) -> str:
    return mint_token(settings, call_id=call_id, tenant_id=TENANT_ID, purpose=purpose, ttl_s=ttl_s, now=NOW)


def test_token_is_77_characters_in_the_v1_layout():
    token = mint(purpose="callback")
    version, payload, mac = token.split(".")
    raw = base64.urlsafe_b64decode(payload + "=")
    assert (len(token), version, "=" in token) == (77, "v1", False)
    assert raw == CALL_ID.bytes + TENANT_ID.bytes + (1790500576).to_bytes(4, "big") + bytes([1, 2])
    assert base64.urlsafe_b64decode(mac + "==") == hmac.new(bytes(range(32)), raw, hashlib.sha256).digest()[:16]


def test_token_round_trips_its_claims():
    claims = verify_token(SETTINGS, mint(ttl_s=MEDIA_TTL_S), purpose="media", now=NOW + 59)
    assert claims == CallTokenClaims(call_id=CALL_ID, tenant_id=TENANT_ID, exp=1790500576, kid=1, purpose="media")


def test_wrong_purpose_is_invalid():
    with pytest.raises(TokenInvalid, match="not a callback token"):
        verify_token(SETTINGS, mint(purpose="media"), purpose="callback", now=NOW)


def test_tampered_payload_or_mac_is_invalid():
    token, other = mint(), mint(call_id=OTHER_CALL_ID)
    _, payload, mac = token.split(".")
    _, other_payload, other_mac = other.split(".")
    padding_bits_flipped = token[:-1] + chr(ord(token[-1]) + 1)
    for bad in (
        f"v1.{other_payload}.{mac}",
        f"v1.{payload}.{other_mac}",
        padding_bits_flipped,
        "v2" + token[2:],
        token + "A",
        token[:-1],
        token[:3] + "+" + token[4:],
        "",
    ):
        with pytest.raises(TokenInvalid):
            verify_token(SETTINGS, bad, purpose="media", now=NOW)


def test_unknown_kid_is_invalid():
    token = mint(token_settings({2: key(1)}, active=2))
    with pytest.raises(TokenInvalid, match="unknown kid 2"):
        verify_token(SETTINGS, token, purpose="media", now=NOW)


def test_expired_token_raises_expired():
    token = mint(ttl_s=60)
    assert verify_token(SETTINGS, token, purpose="media", now=1790500575.999).exp == 1790500576
    with pytest.raises(TokenExpired):
        verify_token(SETTINGS, token, purpose="media", now=1790500576)
    assert issubclass(TokenExpired, TokenError) and issubclass(TokenInvalid, TokenError)
    assert not issubclass(TokenExpired, TokenInvalid)


def test_kid_rotation_keeps_old_tokens_valid_while_their_key_exists():
    old = mint(SETTINGS)
    rotated = token_settings({1: key(0), 2: key(1)}, active=2)
    assert verify_token(rotated, old, purpose="media", now=NOW).kid == 1
    assert verify_token(rotated, mint(rotated), purpose="media", now=NOW).kid == 2
    with pytest.raises(TokenInvalid, match="unknown kid 1"):
        verify_token(token_settings({2: key(1)}, active=2), old, purpose="media", now=NOW)


def test_callback_ttl_outlives_the_call():
    assert (MEDIA_TTL_S, callback_ttl_s(600), callback_ttl_s(300)) == (60, 1590, 1290)
