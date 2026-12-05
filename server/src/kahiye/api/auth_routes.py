from datetime import datetime
from typing import Annotated
from uuid import UUID

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError, error_body
from kahiye.api.principal import User
from kahiye.api.session import (
    SessionUser,
    clear_session_cookies,
    client_ip,
    cookie_names,
    origin_checked,
    set_session_cookies,
)
from kahiye.auth import service, sessions, throttle
from kahiye.auth.passwords import PasswordRejected
from kahiye.auth.service import CurrentPasswordWrong, LoginFailed, TokenInvalid, UserInfo
from kahiye.auth.sessions import NewSession
from kahiye.contracts.authapi import (
    InviteAccept,
    LoginBody,
    Me,
    MembershipView,
    PasswordChange,
    ResetConfirm,
    ResetRequest,
    SessionView,
    UserView,
)
from kahiye.core.email import deliver
from kahiye.emails import EmailKind, duration_text, render_email, reset_link

Deps = Annotated[ApiDeps, Depends(api_deps)]
logger = structlog.get_logger()
REJECTIONS = {
    "too_short": "the password must be at least 12 characters",
    "too_long": "the password must be at most 128 characters",
    "breached": "this password appears in a list of commonly used passwords",
    "contains_email": "the password must not contain your email address",
}
RESET_ACCEPTED = {"accepted": True}


def rejected(err: PasswordRejected, field: str) -> ApiError:
    detail = [{"loc": ["body", field], "msg": REJECTIONS[err.reason], "type": err.reason}]
    return ApiError(422, "password_rejected", REJECTIONS[err.reason], detail)


async def enforce(deps: ApiDeps, key: str, limit: throttle.Limit) -> None:
    wait = await throttle.hit(deps.auth_db, key, limit, deps.clock())
    if wait is not None:
        raise ApiError(429, "rate_limited", "too many attempts; try again later", headers={"Retry-After": str(wait)})


async def memberships(deps: ApiDeps, user_id: UUID) -> list[MembershipView]:
    async with deps.db.connect() as conn:
        rows = await conn.execute(text("SELECT * FROM platform.user_memberships(:uid)"), {"uid": user_id})
        return [MembershipView(tenant_id=r.tenant_id, slug=r.slug, role=r.role, status=r.status) for r in rows]


async def me_view(deps: ApiDeps, user: UserInfo | SessionUser) -> Me:
    user_id = user.id if isinstance(user, UserInfo) else user.user_id
    view = UserView(
        id=user_id, email=user.email, display_name=user.display_name, is_platform_admin=user.is_platform_admin
    )
    return Me(user=view, memberships=await memberships(deps, user_id))


async def send(deps: ApiDeps, kind: EmailKind, to: str, **values: str) -> None:
    """A background email; a failure is logged (never the address or link) and never escapes the task."""
    try:
        await deliver(deps.email, render_email(kind, to, **values))
    except Exception:
        logger.exception("auth_email_failed", kind=kind)


def lockout_mail(tasks: BackgroundTasks, deps: ApiDeps, email: str | None, until: datetime | None) -> None:
    if email and until:
        tasks.add_task(send, deps, "lockout", email, until=until.strftime("%Y-%m-%d %H:%M UTC"))


def refusal(status: int, code: str, message: str, tasks: BackgroundTasks) -> JSONResponse:
    """An error response that still runs the queued emails; exception handlers drop background tasks."""
    return JSONResponse(error_body(code, message), status_code=status, background=tasks)


async def start_session(request: Request, response: Response, deps: ApiDeps, new: NewSession) -> None:
    """Set the new session's cookies, revoking the session the browser carried before."""
    if (previous := request.cookies.get(cookie_names(deps.settings)[0])) is not None:
        await sessions.revoke_token(deps.auth_db, previous, "logout", deps.clock())
    set_session_cookies(response, deps.settings, new)


async def login(
    body: LoginBody,
    request: Request,
    response: Response,
    tasks: BackgroundTasks,
    deps: Deps,
    _: Annotated[None, Depends(origin_checked)],
) -> Me | JSONResponse:
    ip = client_ip(request, deps.settings)
    await enforce(deps, throttle.login_ip_key(ip), throttle.LOGIN_IP)
    try:
        user, new = await service.login(
            deps.auth_db,
            body.email,
            body.password,
            ip=ip,
            user_agent=request.headers.get("user-agent"),
            now=deps.clock(),
        )
    except LoginFailed as failed:
        lockout_mail(tasks, deps, failed.email, failed.locked_until)
        return refusal(401, "invalid_credentials", "invalid email or password", tasks)
    await start_session(request, response, deps, new)
    return await me_view(deps, user)


async def logout(user: User, deps: Deps) -> Response:
    await sessions.revoke(deps.auth_db, user.user_id, user.session_id, "logout", deps.clock())
    out = Response(status_code=204)
    clear_session_cookies(out, deps.settings)
    return out


async def me(user: User, deps: Deps) -> Me:
    return await me_view(deps, user)


async def list_sessions(user: User, deps: Deps) -> list[SessionView]:
    rows = await sessions.list_sessions(deps.auth_db, user.user_id, deps.clock())
    return [
        SessionView(
            id=r.id,
            current=r.id == user.session_id,
            created_at=r.created_at,
            last_seen_at=r.last_seen_at,
            ip=r.ip,
            user_agent=r.user_agent,
        )
        for r in rows
    ]


async def delete_session(session_id: UUID, user: User, deps: Deps) -> Response:
    if not await sessions.revoke(deps.auth_db, user.user_id, session_id, "user_revoked", deps.clock()):
        raise ApiError(404, "not_found", "no such session")
    out = Response(status_code=204)
    if session_id == user.session_id:
        clear_session_cookies(out, deps.settings)
    return out


async def change_password(body: PasswordChange, user: User, tasks: BackgroundTasks, deps: Deps) -> Response:
    try:
        info = await service.change_password(
            deps.auth_db, user.user_id, user.session_id, body.current_password, body.new_password, deps.clock()
        )
    except PasswordRejected as err:
        raise rejected(err, "new_password") from err
    except CurrentPasswordWrong as wrong:
        lockout_mail(tasks, deps, wrong.email, wrong.locked_until)
        return refusal(403, "current_password_wrong", "the current password is wrong", tasks)
    tasks.add_task(send, deps, "password_changed", info.email)
    return Response(status_code=204, background=tasks)


async def reset_in_background(deps: ApiDeps, email: str, over_limit: bool) -> None:
    if over_limit:
        return
    try:
        issued = await service.request_reset(deps.auth_db, email, deps.clock())
    except Exception:
        logger.exception("auth_email_failed", kind="password_reset")
        return
    if issued is not None:
        user, token = issued
        await send(
            deps,
            "password_reset",
            user.email,
            link=reset_link(deps.settings, token),
            valid_for=duration_text(service.RESET_TTL),
        )


async def request_reset(
    body: ResetRequest,
    request: Request,
    tasks: BackgroundTasks,
    deps: Deps,
    _: Annotated[None, Depends(origin_checked)],
) -> Response:
    await enforce(deps, throttle.reset_ip_key(client_ip(request, deps.settings)), throttle.RESET_IP)
    wait = await throttle.hit(deps.auth_db, throttle.reset_email_key(body.email), throttle.RESET_EMAIL, deps.clock())
    tasks.add_task(reset_in_background, deps, body.email, wait is not None)
    return JSONResponse(RESET_ACCEPTED, status_code=202, background=tasks)


async def confirm_reset(
    body: ResetConfirm,
    request: Request,
    tasks: BackgroundTasks,
    deps: Deps,
    _: Annotated[None, Depends(origin_checked)],
) -> Response:
    await enforce(deps, throttle.token_ip_key(client_ip(request, deps.settings)), throttle.TOKEN_IP)
    try:
        user = await service.confirm_reset(deps.auth_db, body.token, body.new_password, deps.clock())
    except TokenInvalid as err:
        raise ApiError(400, "token_invalid", "this link is invalid or has expired") from err
    except PasswordRejected as err:
        raise rejected(err, "new_password") from err
    tasks.add_task(send, deps, "password_changed", user.email)
    return Response(status_code=204, background=tasks)


async def accept_invite(
    body: InviteAccept,
    request: Request,
    response: Response,
    deps: Deps,
    _: Annotated[None, Depends(origin_checked)],
) -> Me:
    ip = client_ip(request, deps.settings)
    await enforce(deps, throttle.token_ip_key(ip), throttle.TOKEN_IP)
    try:
        user, new = await service.accept_invite(
            deps.auth_db,
            body.token,
            body.password,
            body.display_name,
            ip=ip,
            user_agent=request.headers.get("user-agent"),
            now=deps.clock(),
        )
    except TokenInvalid as err:
        raise ApiError(400, "token_invalid", "this link is invalid or has expired") from err
    except PasswordRejected as err:
        raise rejected(err, "password") from err
    await start_session(request, response, deps, new)
    return await me_view(deps, user)


def mount(router: APIRouter) -> None:
    router.add_api_route("/auth/login", login, methods=["POST"], response_model=Me)
    router.add_api_route("/auth/logout", logout, methods=["POST"], status_code=204)
    router.add_api_route("/me", me, methods=["GET"])
    router.add_api_route("/auth/sessions", list_sessions, methods=["GET"])
    router.add_api_route("/auth/sessions/{session_id}", delete_session, methods=["DELETE"], status_code=204)
    router.add_api_route("/auth/password", change_password, methods=["POST"], status_code=204)
    router.add_api_route("/auth/password-reset", request_reset, methods=["POST"], status_code=202)
    router.add_api_route("/auth/password-reset/confirm", confirm_reset, methods=["POST"], status_code=204)
    router.add_api_route("/auth/invitations/accept", accept_invite, methods=["POST"], response_model=Me)
