import base64
from datetime import UTC, datetime
from uuid import UUID

from fastapi import Response
from pydantic import SecretStr
from starlette.requests import Request

from kahiye.api.session import clear_session_cookies, client_ip, cookie_names, set_session_cookies
from kahiye.auth.sessions import NewSession
from kahiye.auth.tokens import csrf_token
from kahiye.core.settings import Settings

KEY = base64.b64encode(bytes(range(32))).decode()
SESSION = NewSession(UUID("00000000-0000-4000-8000-0000000000aa"), "tok-value", datetime(2026, 10, 30, tzinfo=UTC))


def settings(env: str = "test", **extra) -> Settings:
    return Settings.model_construct(
        env=env, csrf_key=SecretStr(KEY), trusted_proxy_hops=extra.pop("trusted_proxy_hops", 0), **extra
    )


def request(client: str | None, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "client": (client, 1) if client else None,
    }
    return Request(scope)


def set_cookies(response: Response) -> dict[str, str]:
    headers = [value.decode() for key, value in response.raw_headers if key == b"set-cookie"]
    return {header.split("=", 1)[0]: header for header in headers}


def test_cookie_names_by_environment():
    assert cookie_names(settings("dev")) == ("kahiye_session", "kahiye_csrf")
    assert cookie_names(settings("test")) == ("kahiye_session", "kahiye_csrf")
    assert cookie_names(settings("staging")) == ("__Host-kahiye_session", "__Host-kahiye_csrf")
    assert cookie_names(settings("prod")) == ("__Host-kahiye_session", "__Host-kahiye_csrf")


def test_deployed_cookies_are_secure_and_session_is_http_only():
    response = Response()
    set_session_cookies(response, settings("prod"), SESSION)
    cookies = set_cookies(response)
    session, csrf = cookies["__Host-kahiye_session"], cookies["__Host-kahiye_csrf"]
    assert session.startswith("__Host-kahiye_session=tok-value;")
    for header in (session, csrf):
        assert "Secure" in header and "Path=/" in header and "SameSite=lax" in header and "Max-Age=604800" in header
    assert "HttpOnly" in session
    assert "HttpOnly" not in csrf
    assert "Domain" not in session


def test_local_cookies_are_not_secure_and_csrf_matches_the_derivation():
    from kahiye.api.session import csrf_key

    response = Response()
    set_session_cookies(response, settings("dev"), SESSION)
    cookies = set_cookies(response)
    assert "Secure" not in cookies["kahiye_session"] and "Secure" not in cookies["kahiye_csrf"]
    expected = csrf_token(csrf_key(settings("dev")), SESSION.id)
    assert cookies["kahiye_csrf"].startswith(f"kahiye_csrf={expected};")


def test_clear_expires_both_cookies():
    response = Response()
    clear_session_cookies(response, settings("prod"))
    cookies = set_cookies(response)
    assert set(cookies) == {"__Host-kahiye_session", "__Host-kahiye_csrf"}
    assert all("Max-Age=0" in header and "Path=/" in header for header in cookies.values())


def test_client_ip_ignores_forwarded_header_without_a_trusted_proxy():
    assert client_ip(request("10.0.0.9", "1.2.3.4"), settings(trusted_proxy_hops=0)) == "10.0.0.9"


def test_client_ip_takes_the_entry_the_trusted_proxy_appended():
    assert client_ip(request("10.0.0.9", "6.6.6.6, 1.2.3.4"), settings(trusted_proxy_hops=1)) == "1.2.3.4"
    assert client_ip(request("10.0.0.9", "6.6.6.6, 1.2.3.4, 10.1.1.1"), settings(trusted_proxy_hops=2)) == "1.2.3.4"


def test_client_ip_falls_back_when_the_chain_is_short_or_malformed():
    assert client_ip(request("10.0.0.9"), settings(trusted_proxy_hops=1)) == "10.0.0.9"
    assert client_ip(request("10.0.0.9", "1.2.3.4"), settings(trusted_proxy_hops=2)) == "10.0.0.9"
    assert client_ip(request("10.0.0.9", "not-an-ip"), settings(trusted_proxy_hops=1)) == "10.0.0.9"
    assert client_ip(request(None), settings()) == "0.0.0.0"
