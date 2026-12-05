import base64
import hashlib
import hmac
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request, Response

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.auth import sessions
from kahiye.auth.sessions import NewSession
from kahiye.auth.tokens import csrf_matches, csrf_token
from kahiye.core.settings import DEPLOYED, Settings

CSRF_HEADER = "X-Kahiye-CSRF"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_KEY_BYTES = 32
CSRF_KEY_LABEL = b"kahiye/csrf/v1"
NO_CLIENT = "0.0.0.0"


@dataclass(frozen=True)
class SessionUser:
    session_id: UUID
    user_id: UUID
    email: str
    display_name: str | None
    is_platform_admin: bool
    ip: str


def csrf_key(settings: Settings) -> bytes:
    """A key derived for CSRF alone, so it never doubles as a session-signing, token or KMS key."""
    configured = settings.csrf_key
    raw = base64.b64decode(configured.get_secret_value()) if configured else b""
    if len(raw) < CSRF_KEY_BYTES:
        raise ValueError(f"KAHIYE_CSRF_KEY must be base64 of at least {CSRF_KEY_BYTES} bytes")
    return hmac.new(raw, CSRF_KEY_LABEL, hashlib.sha256).digest()


def cookie_names(settings: Settings) -> tuple[str, str]:
    prefix = "__Host-" if settings.env in DEPLOYED else ""
    return f"{prefix}kahiye_session", f"{prefix}kahiye_csrf"


def set_session_cookies(response: Response, settings: Settings, new: NewSession) -> None:
    session_name, csrf_name = cookie_names(settings)
    secure = settings.env in DEPLOYED
    max_age = int(sessions.ABSOLUTE.total_seconds())
    response.set_cookie(
        session_name, new.token, max_age=max_age, path="/", secure=secure, httponly=True, samesite="lax"
    )
    response.set_cookie(
        csrf_name,
        csrf_token(csrf_key(settings), new.id),
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    session_name, csrf_name = cookie_names(settings)
    secure = settings.env in DEPLOYED
    response.delete_cookie(session_name, path="/", secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(csrf_name, path="/", secure=secure, httponly=False, samesite="lax")


def client_ip(request: Request, settings: Settings) -> str:
    peer = request.client.host if request.client else NO_CLIENT
    hops = settings.trusted_proxy_hops
    if hops <= 0:
        return peer
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if len(forwarded) < hops:
        return peer
    try:
        return str(ip_address(forwarded[-hops]))
    except ValueError:
        return peer


def signed_out() -> ApiError:
    return ApiError(401, "unauthenticated", "sign in to continue")


def has_session_cookie(request: Request, deps: ApiDeps) -> bool:
    return cookie_names(deps.settings)[0] in request.cookies


def ambiguous() -> ApiError:
    return ApiError(400, "ambiguous_credentials", "send either the session cookie or an Authorization header, not both")


async def optional_user(
    request: Request,
    deps: Annotated[ApiDeps, Depends(api_deps)],
    authorization: Annotated[str | None, Header()] = None,
) -> SessionUser | None:
    token = request.cookies.get(cookie_names(deps.settings)[0])
    if token is None:
        return None
    if authorization is not None:
        raise ambiguous()
    info = await sessions.validate(deps.auth_db, token, deps.clock())
    if info is None:
        return None
    return SessionUser(
        info.id, info.user_id, info.email, info.display_name, info.is_platform_admin, client_ip(request, deps.settings)
    )


def check_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != settings.app_origin.rstrip("/"):
        raise ApiError(403, "origin_refused", "this origin may not call the api")


async def origin_checked(request: Request, deps: Annotated[ApiDeps, Depends(api_deps)]) -> None:
    check_origin(request, deps.settings)


def check_csrf(request: Request, deps: ApiDeps, user: SessionUser) -> None:
    if request.method not in UNSAFE_METHODS:
        return
    check_origin(request, deps.settings)
    if not csrf_matches(csrf_key(deps.settings), user.session_id, request.headers.get(CSRF_HEADER)):
        raise ApiError(403, "csrf_failed", f"cookie-authenticated writes need a valid {CSRF_HEADER} header")


async def current_user(
    request: Request,
    deps: Annotated[ApiDeps, Depends(api_deps)],
    user: Annotated[SessionUser | None, Depends(optional_user)],
) -> SessionUser:
    if user is None:
        raise signed_out()
    check_csrf(request, deps, user)
    return user
