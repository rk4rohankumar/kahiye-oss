import re
from datetime import timedelta
from pathlib import Path
from typing import get_args

import pytest
from structlog.testing import capture_logs

from kahiye.core.email import Email, deliver
from kahiye.core.settings import load_settings
from kahiye.emails import TEMPLATES, EmailKind, duration_text, invite_link, login_link, render_email, reset_link

VALUES: dict[EmailKind, dict[str, str]] = {
    "invite": {"link": "http://localhost:3000/invite/TOK", "tenant_name": "Acme Dental", "valid_for": "72 hours"},
    "password_reset": {"link": "http://localhost:3000/reset/TOK", "valid_for": "30 minutes"},
    "password_changed": {},
    "lockout": {"until": "2026-10-23 10:30 UTC"},
    "member_added": {"tenant_name": "Acme Dental", "link": "http://localhost:3000/login"},
    "lookup_auth_failed": {"host": "lookup.example.test", "link": "http://localhost:3000/settings"},
}


def test_every_kind_renders_subject_and_body_with_values():
    assert set(VALUES) == set(get_args(EmailKind))
    for kind, values in VALUES.items():
        email = render_email(kind, "ops@example.test", **values)
        assert email.to == "ops@example.test"
        assert email.subject and "\n" not in email.subject and not email.subject.startswith("Subject:")
        assert email.text.strip()
        for value in values.values():
            assert value in email.text
    assert "Acme Dental" in render_email("invite", "a@example.test", **VALUES["invite"]).text
    assert "10:30 UTC" in render_email("lockout", "a@example.test", **VALUES["lockout"]).text


def test_missing_value_raises_key_error():
    with pytest.raises(KeyError):
        render_email("invite", "a@example.test", link="x")


def test_templates_contain_no_callee_placeholders():
    files = list(Path(TEMPLATES).glob("*.txt"))
    assert len(files) == 6
    for path in files:
        assert not re.search(r"\$\{?(contact|lookup|memory)", path.read_text(encoding="utf-8"))


def test_app_origin_defaults(monkeypatch):
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    assert load_settings().app_origin == "http://localhost:3000"
    monkeypatch.setenv("KAHIYE_BASE_DOMAIN", "kahiye.example")
    monkeypatch.setenv("KAHIYE_EMAIL_BACKEND", "console")
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    assert load_settings().app_origin == "https://app.kahiye.example"
    monkeypatch.setenv("KAHIYE_APP_ORIGIN", "http://localhost:4000")
    assert load_settings().app_origin == "http://localhost:4000"


def test_links_use_the_origin(monkeypatch):
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    settings = load_settings()
    assert invite_link(settings, "abc") == "http://localhost:3000/invite/abc"
    assert reset_link(settings, "abc") == "http://localhost:3000/reset/abc"
    assert login_link(settings) == "http://localhost:3000/login"


def test_links_drop_a_trailing_slash_on_the_origin(monkeypatch):
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    monkeypatch.setenv("KAHIYE_APP_ORIGIN", "http://localhost:4000/")
    settings = load_settings()
    assert invite_link(settings, "abc") == "http://localhost:4000/invite/abc"
    assert reset_link(settings, "abc") == "http://localhost:4000/reset/abc"
    assert login_link(settings) == "http://localhost:4000/login"


def test_ttl_text_comes_from_the_token_lifetimes():
    assert (duration_text(timedelta(hours=72)), duration_text(timedelta(minutes=30))) == ("72 hours", "30 minutes")
    assert (duration_text(timedelta(hours=1)), duration_text(timedelta(minutes=1))) == ("1 hour", "1 minute")
    invite = render_email("invite", "a@example.test", **(VALUES["invite"] | {"valid_for": "48 hours"}))
    reset = render_email("password_reset", "a@example.test", **(VALUES["password_reset"] | {"valid_for": "15 minutes"}))
    assert "48 hours" in invite.text and "72 hours" not in invite.text
    assert "15 minutes" in reset.text and "30 minutes" not in reset.text
    for path in Path(TEMPLATES).glob("*.txt"):
        assert not re.search(r"\d+ (hours|minutes)", path.read_text(encoding="utf-8")), path.name


def test_subject_values_collapse_whitespace():
    email = render_email("invite", "a@example.test", **(VALUES["invite"] | {"tenant_name": "Acme\r\nBcc:  x\t"}))
    assert email.subject == "You are invited to Acme Bcc: x on kahiye"


class Boom:
    def send(self, email: Email) -> None:
        raise RuntimeError("smtp down for ops@example.test")


class Ok:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    def send(self, email: Email) -> None:
        self.sent.append(email)


async def test_deliver_returns_false_and_logs_on_backend_error():
    email = Email(to="ops@example.test", subject="Reset", text="http://localhost:3000/reset/SECRETTOKEN")
    with capture_logs() as logs:
        assert await deliver(Boom(), email) is False
    assert [log["event"] for log in logs] == ["email_send_failed"]
    assert "ops@example.test" not in str(logs)
    assert "SECRETTOKEN" not in str(logs)


async def test_deliver_returns_true_on_success():
    backend = Ok()
    email = Email(to="ops@example.test", subject="Hi", text="body")
    assert await deliver(backend, email) is True
    assert backend.sent == [email]
