import base64
import hashlib
import hmac
import re
import struct
from uuid import UUID

from pydantic import SecretStr

from kahiye.contracts.tokens import PURPOSE_CODES, CallTokenClaims, TokenPurpose
from kahiye.core.settings import Settings

MEDIA_TTL_S = 60
TEST_TTL_S = 300
PAYLOAD = struct.Struct(">16s16sIBB")
MAC_BYTES = 16
LAYOUT = re.compile(r"v1\.([A-Za-z0-9_-]{51})\.([A-Za-z0-9_-]{22})")


class TokenError(Exception):
    pass


class TokenInvalid(TokenError):
    pass


class TokenExpired(TokenError):
    pass


def callback_ttl_s(max_duration_s: int) -> int:
    return 30 + max_duration_s + 60 + 900


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(key: SecretStr, payload: bytes) -> bytes:
    return hmac.new(base64.b64decode(key.get_secret_value()), payload, hashlib.sha256).digest()[:MAC_BYTES]


def mint_token(
    settings: Settings, *, call_id: UUID, tenant_id: UUID, purpose: TokenPurpose, ttl_s: int, now: float
) -> str:
    kid = settings.token_active_kid
    payload = PAYLOAD.pack(call_id.bytes, tenant_id.bytes, int(now) + ttl_s, kid, PURPOSE_CODES[purpose])
    return f"v1.{_encode(payload)}.{_encode(_mac(settings.token_keys[kid], payload))}"


def verify_token(
    settings: Settings, token: str, *, purpose: TokenPurpose, now: float, allow_expired: bool = False
) -> CallTokenClaims:
    if (match := LAYOUT.fullmatch(token)) is None:
        raise TokenInvalid("malformed token")
    payload, mac = _decode(match[1]), _decode(match[2])
    if _encode(payload) != match[1] or _encode(mac) != match[2]:
        raise TokenInvalid("non-canonical token")
    call_id, tenant_id, exp, kid, code = PAYLOAD.unpack(payload)
    if (key := settings.token_keys.get(kid)) is None:
        raise TokenInvalid(f"unknown kid {kid}")
    if not hmac.compare_digest(mac, _mac(key, payload)):
        raise TokenInvalid("bad mac")
    if code != PURPOSE_CODES[purpose]:
        raise TokenInvalid(f"not a {purpose} token")
    if exp <= now and not allow_expired:
        raise TokenExpired("token expired")
    return CallTokenClaims(
        call_id=UUID(bytes=call_id), tenant_id=UUID(bytes=tenant_id), exp=exp, kid=kid, purpose=purpose
    )
