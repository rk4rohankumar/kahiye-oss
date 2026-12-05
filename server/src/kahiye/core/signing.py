import hashlib
import hmac
import secrets
from collections.abc import Sequence

SIGNATURE_HEADER = "X-Kahiye-Signature"


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def _digest(secret: str, body: bytes, t: int) -> str:
    return hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


def sign(signing_secrets: Sequence[str], body: bytes, t: int) -> str:
    return ",".join([f"t={t}", *(f"v1={_digest(secret, body, t)}" for secret in signing_secrets)])


def verify(header: str, body: bytes, secret: str, *, now: int, tolerance_s: int = 300) -> bool:
    pairs = [part.partition("=") for part in header.split(",")]
    stamps = [value for key, _, value in pairs if key == "t"]
    if len(stamps) != 1 or not (stamps[0].isascii() and stamps[0].isdigit()) or abs(now - int(stamps[0])) > tolerance_s:
        return False
    expected = _digest(secret, body, int(stamps[0]))
    return any(hmac.compare_digest(value.encode(), expected.encode()) for key, _, value in pairs if key == "v1")
