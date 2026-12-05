from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.auth import service
from kahiye.contracts.authapi import InvitationCreate, InvitationResult, MemberPatch, MemberView
from kahiye.core.audit import Actor
from kahiye.core.email import deliver
from kahiye.emails import duration_text, invite_link, login_link, render_email
from kahiye.tenants import members
from kahiye.tenants.members import MemberRow

Deps = Annotated[ApiDeps, Depends(api_deps)]
Manager = Annotated[Principal, Depends(needs("members:invite"))]
Owner = Annotated[Principal, Depends(needs("members:write"))]


def view(row: MemberRow) -> MemberView:
    return MemberView(**vars(row))


def owner_only() -> ApiError:
    return ApiError(403, "role_insufficient", "only an owner can grant, change or remove the owner role")


def invalid_email() -> ApiError:
    detail = [{"loc": ["body", "email"], "msg": "enter a valid email address", "type": "invalid_email"}]
    return ApiError(422, "validation_failed", "the request is invalid", detail)


def already_member(role: str) -> ApiError:
    message = f"this person is already a member with the {role} role"
    detail = [{"loc": ["body", "email"], "msg": message, "type": "already_member", "ctx": {"role": role}}]
    return ApiError(409, "already_member", message, detail)


async def invite_mail(deps: ApiDeps, row: MemberRow, token: str | None, tenant_name: str) -> bool:
    """Email an invite link (new or still-invited user) or a sign-in notice (active user); False if it failed."""
    if token is not None:
        mail = render_email(
            "invite",
            row.email,
            tenant_name=tenant_name,
            link=invite_link(deps.settings, token),
            valid_for=duration_text(service.INVITE_TTL),
        )
    else:
        mail = render_email("member_added", row.email, tenant_name=tenant_name, link=login_link(deps.settings))
    return await deliver(deps.email, mail)


async def invite(
    deps: ApiDeps, tenant_id: UUID, raw_email: str, role: str, actor: Actor
) -> tuple[MemberRow, bool, bool]:
    """Invite or re-invite one person; returns the member, whether the membership is new, and whether the email left.

    A re-invite never changes the role: an existing member asked for with another role, or an active member, is 409.
    """
    try:
        email = service.checked_email(raw_email)
    except service.InvalidEmail as err:
        raise invalid_email() from err
    existing = await members.member_by_email(deps.db, tenant_id, email)
    if existing is not None and (existing.role != role or existing.status != "invited"):
        raise already_member(existing.role)
    issued = await service.issue_invite(deps.auth_db, email, created_by=actor.id, now=deps.clock())
    created = await members.add_membership(deps.db, tenant_id, issued.user.id, role, actor)
    row = await members.get_member(deps.db, tenant_id, issued.user.id)
    assert row is not None
    if not created and (row.role != role or issued.user.status != "invited"):
        raise already_member(row.role)
    sent = await invite_mail(deps, row, issued.token, await members.tenant_name(deps.db, tenant_id))
    return row, created, sent


async def list_all(deps: Deps, caller: Annotated[Principal, Depends(needs("members:read"))]) -> list[MemberView]:
    return [view(row) for row in await members.list_members(deps.db, caller.tenant_id)]


async def invite_member(body: InvitationCreate, response: Response, deps: Deps, caller: Manager) -> InvitationResult:
    if body.role == "owner" and caller.role != "owner":
        raise owner_only()
    row, created, sent = await invite(deps, caller.tenant_id, body.email, body.role, caller.actor)
    response.status_code = 201 if created else 200
    return InvitationResult(member=view(row), email_sent=sent)


async def patch_member(user_id: UUID, body: MemberPatch, deps: Deps, caller: Owner) -> MemberView:
    try:
        row = await members.set_role(deps.db, caller.tenant_id, user_id, body.role, caller.actor)
    except members.NotAMember as err:
        raise ApiError(404, "not_found", "no such member") from err
    except members.LastOwner as err:
        raise ApiError(409, "last_owner", "a tenant must keep at least one owner") from err
    return view(row)


async def remove_member(user_id: UUID, deps: Deps, caller: Owner) -> Response:
    try:
        await members.remove(deps.db, caller.tenant_id, user_id, caller.actor)
    except members.NotAMember as err:
        raise ApiError(404, "not_found", "no such member") from err
    except members.LastOwner as err:
        raise ApiError(409, "last_owner", "a tenant must keep at least one owner") from err
    return Response(status_code=204)


def mount(router: APIRouter) -> None:
    router.add_api_route("/members", list_all, methods=["GET"])
    router.add_api_route("/members", invite_member, methods=["POST"], status_code=201)
    router.add_api_route("/members/{user_id}", patch_member, methods=["PATCH"])
    router.add_api_route("/members/{user_id}", remove_member, methods=["DELETE"], status_code=204)
