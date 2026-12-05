import gzip
from importlib import resources

from argon2 import PasswordHasher
from argon2.profiles import RFC_9106_LOW_MEMORY

from kahiye.auth.passwords import (
    DUMMY_HASH,
    MAX_LEN,
    MIN_LEN,
    PasswordRejected,
    breached_list,
    check_policy,
    hash_password,
    needs_rehash,
    verify_password,
)


def reason(password: str, email: str = "x@y.test") -> str | None:
    try:
        check_policy(password, email)
    except PasswordRejected as exc:
        return exc.reason
    return None


async def test_hasher_uses_rfc9106_low_memory() -> None:
    encoded = await hash_password("correct horse battery staple")
    assert encoded.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert await verify_password(encoded, "correct horse battery staple")
    assert not await verify_password(encoded, "correct horse battery stapl")
    assert not needs_rehash(encoded)


def test_needs_rehash_flags_weaker_parameters() -> None:
    weaker = PasswordHasher(
        time_cost=2,
        memory_cost=RFC_9106_LOW_MEMORY.memory_cost,
        parallelism=RFC_9106_LOW_MEMORY.parallelism,
    ).hash("whatever it is")
    assert needs_rehash(weaker)


def test_policy_lengths() -> None:
    assert (MIN_LEN, MAX_LEN) == (12, 128)
    assert reason("q" * 11) == "too_short"
    assert reason("q" * 129) == "too_long"
    assert reason("Zq9#" * 3) is None
    assert reason("Zq9#" * 32) is None


def test_policy_refuses_breached_case_insensitive() -> None:
    entry = next(p for p in breached_list() if len(p) >= 12)
    assert reason(entry.upper()) == "breached"
    assert reason(entry) == "breached"


def test_policy_refuses_email_local_part() -> None:
    assert reason("my priyanka.r pass", "Priyanka.R@x.test") == "contains_email"


def test_policy_ignores_short_local_part() -> None:
    assert reason("an ab unusual phrase", "ab@x.test") is None


def test_breached_list_has_100000_entries() -> None:
    data = resources.files("kahiye.auth").joinpath("data/common-passwords.txt.gz")
    with data.open("rb") as raw:
        assert len(gzip.decompress(raw.read()).decode().splitlines()) == 100_000
    assert len(breached_list()) > 95_000
    assert all(p == p.lower() for p in breached_list())


async def test_unknown_email_dummy_hash_never_verifies() -> None:
    assert DUMMY_HASH.startswith("$argon2id$")
    for guess in ("", "password", "x" * 40):
        assert not await verify_password(DUMMY_HASH, guess)
