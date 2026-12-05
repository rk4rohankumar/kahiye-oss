import base64
import hashlib
import hmac
import secrets
from uuid import UUID


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def new_token() -> str:
    return _b64(secrets.token_bytes(32))


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def csrf_token(key: bytes, session_id: UUID) -> str:
    return _b64(hmac.new(key, session_id.bytes, hashlib.sha256).digest())


def csrf_matches(key: bytes, session_id: UUID, header: str | None) -> bool:
    if not header:
        return False
    return hmac.compare_digest(csrf_token(key, session_id).encode("ascii"), header.encode("utf-8"))
