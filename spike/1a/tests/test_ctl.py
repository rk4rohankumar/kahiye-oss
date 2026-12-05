import getpass

from spike1a.ctl import resolve_auth_token


def _no_prompt(*_args, **_kwargs):
    raise AssertionError("should not prompt: a token was already available")


def test_auth_token_given_on_the_command_line_is_used_as_is(monkeypatch):
    monkeypatch.setattr(getpass, "getpass", _no_prompt)
    assert resolve_auth_token("SAxxxx", "tok-on-cli") == "tok-on-cli"


def test_auth_token_read_from_env_when_auth_id_given_without_token(monkeypatch):
    monkeypatch.setattr(getpass, "getpass", _no_prompt)
    monkeypatch.setenv("SPIKE_SUB_AUTH_TOKEN", "env-secret")
    assert resolve_auth_token("SAxxxx", None) == "env-secret"


def test_auth_token_prompted_when_auth_id_given_and_env_unset(monkeypatch):
    monkeypatch.delenv("SPIKE_SUB_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(getpass, "getpass", lambda *a, **k: "typed-secret")
    assert resolve_auth_token("SAxxxx", None) == "typed-secret"


def test_no_auth_id_leaves_token_unchanged(monkeypatch):
    monkeypatch.setattr(getpass, "getpass", _no_prompt)
    assert resolve_auth_token(None, None) is None
    assert resolve_auth_token(None, "tok") == "tok"
