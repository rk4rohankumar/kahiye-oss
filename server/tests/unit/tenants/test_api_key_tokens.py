import pytest

from kahiye.tenants.api_keys import SCOPES, parse_token, token_prefix


def test_token_prefix_follows_env_and_tokens_parse():
    assert token_prefix("prod") == "kh_live_"
    assert [token_prefix(env) for env in ("dev", "test", "staging")] == ["kh_test_"] * 3
    assert parse_token("kh_live_0123456789ab_se_cr-et") == ("0123456789ab", "se_cr-et")
    assert parse_token("kh_test_0123456789ab_x") == ("0123456789ab", "x")
    assert SCOPES == ("calls:write", "contacts:write", "compliance:write", "config:write", "read", "builder:test")


@pytest.mark.parametrize(
    "token",
    [
        "",
        "kh_test_",
        "kh_test_0123456789ab",
        "kh_test_0123456789ab_",
        "kh_prod_0123456789ab_secret",
        "kh_test_0123456789AB_secret",
        "kh_test_0123456789a_secret",
        "Bearer kh_test_0123456789ab_secret",
        "kh_test_0123456789ab_sec ret",
    ],
)
def test_malformed_tokens_do_not_parse(token):
    assert parse_token(token) is None
