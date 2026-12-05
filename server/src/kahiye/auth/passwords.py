import asyncio
import gzip
import secrets
from functools import cache
from importlib import resources
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.profiles import RFC_9106_LOW_MEMORY

MIN_LEN = 12
MAX_LEN = 128
_MIN_LOCAL_PART = 3

_hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)

Reason = Literal["too_short", "too_long", "breached", "contains_email"]


class PasswordRejected(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@cache
def breached_list() -> frozenset[str]:
    data = resources.files("kahiye.auth").joinpath("data/common-passwords.txt.gz")
    with data.open("rb") as raw:
        text = gzip.decompress(raw.read()).decode("utf-8")
    return frozenset(line for line in text.splitlines() if line)


def check_policy(password: str, email: str) -> None:
    if len(password) < MIN_LEN:
        raise PasswordRejected("too_short")
    if len(password) > MAX_LEN:
        raise PasswordRejected("too_long")
    folded = password.casefold()
    if folded in breached_list() or password.lower() in breached_list():
        raise PasswordRejected("breached")
    local = email.split("@")[0].casefold()
    if len(local) >= _MIN_LOCAL_PART and local in folded:
        raise PasswordRejected("contains_email")


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(encoded: str, password: str) -> bool:
    def _verify() -> bool:
        try:
            return _hasher.verify(encoded, password)
        except (VerificationError, InvalidHashError):
            return False

    return await asyncio.to_thread(_verify)


def needs_rehash(encoded: str) -> bool:
    return _hasher.check_needs_rehash(encoded)


DUMMY_HASH: str = _hasher.hash(secrets.token_urlsafe(32))
