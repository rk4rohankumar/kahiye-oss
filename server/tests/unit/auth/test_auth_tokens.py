import base64
import hashlib
from uuid import UUID

from kahiye.auth.tokens import csrf_matches, csrf_token, new_token, token_hash

KEY = bytes(range(32))
SID = UUID("00000000-0000-7000-8000-000000000001")
OTHER = UUID("00000000-0000-7000-8000-000000000002")


def test_token_is_43_char_base64url_and_hash_is_sha256() -> None:
    t = new_token()
    assert len(t) == 43
    assert "=" not in t
    assert len(base64.urlsafe_b64decode(t + "=")) == 32
    assert token_hash(t) == hashlib.sha256(t.encode()).digest()
    assert new_token() != t


def test_csrf_token_vector() -> None:
    assert csrf_token(KEY, SID) == "zdhWbgw3x6j46mX0cYpr2dkllPOzCi65YkNGZBumhfw"


def test_csrf_matches_rejects_none_and_other_session() -> None:
    good = csrf_token(KEY, SID)
    assert csrf_matches(KEY, SID, good)
    assert not csrf_matches(KEY, SID, None)
    assert not csrf_matches(KEY, SID, "")
    assert not csrf_matches(KEY, OTHER, good)
    assert not csrf_matches(KEY, SID, "é" * 43)
