from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.models.tenancy import Membership, Tenant

_MEMBERS = (
    "SELECT u.id AS user_id, u.email, u.display_name, u.status, m.role, m.created_at "
    "FROM app.memberships m JOIN app.users u ON u.id = m.user_id "
    "WHERE m.tenant_id = :tid {only} ORDER BY m.created_at, u.email"
)


@dataclass(frozen=True)
class MemberRow:
    user_id: UUID
    email: str
    display_name: str | None
    status: str
    role: str
    created_at: datetime


class LastOwner(Exception):
    pass


class NotAMember(Exception):
    pass


def _created_by(actor: Actor) -> UUID | None:
    return actor.id if actor.kind in ("user", "platform_admin") else None


async def _rows(conn: AsyncConnection, tenant_id: UUID, user_id: UUID | None = None) -> list[MemberRow]:
    query = text(_MEMBERS.format(only="AND m.user_id = :uid" if user_id else ""))
    params = {"tid": tenant_id} | ({"uid": user_id} if user_id else {})
    return [MemberRow(*row) for row in await conn.execute(query, params)]


async def member_by_email(db: AsyncEngine, tenant_id: UUID, email: str) -> MemberRow | None:
    """The member with this (already normalised) email, if any."""
    async with tenant_tx(db, tenant_id) as conn:
        rows = await conn.execute(
            text(_MEMBERS.format(only="AND u.email = :email")), {"tid": tenant_id, "email": email}
        )
        found = [MemberRow(*row) for row in rows]
    return found[0] if found else None


async def list_members(db: AsyncEngine, tenant_id: UUID) -> list[MemberRow]:
    async with tenant_tx(db, tenant_id) as conn:
        return await _rows(conn, tenant_id)


async def get_member(db: AsyncEngine, tenant_id: UUID, user_id: UUID) -> MemberRow | None:
    async with tenant_tx(db, tenant_id) as conn:
        found = await _rows(conn, tenant_id, user_id)
    return found[0] if found else None


async def tenant_name(db: AsyncEngine, tenant_id: UUID) -> str:
    async with tenant_tx(db, tenant_id) as conn:
        return await conn.scalar(select(Tenant.legal_name)) or ""


async def insert_membership(conn: AsyncConnection, tenant_id: UUID, user_id: UUID, role: str, actor: Actor) -> bool:
    inserted = await conn.scalar(
        pg_insert(Membership)
        .values(tenant_id=tenant_id, user_id=user_id, role=role, created_by=_created_by(actor))
        .on_conflict_do_nothing()
        .returning(Membership.user_id)
    )
    if inserted is None:
        return False
    await write_audit(conn, tenant_id, actor, "member.invited", "membership", str(user_id), after={"role": role})
    return True


async def add_membership(db: AsyncEngine, tenant_id: UUID, user_id: UUID, role: str, actor: Actor) -> bool:
    async with tenant_tx(db, tenant_id) as conn:
        return await insert_membership(conn, tenant_id, user_id, role, actor)


async def _locked_role(conn: AsyncConnection, user_id: UUID) -> tuple[str, str, int]:
    """The member's role and status and the active-owner count, owner rows locked against concurrent demotion."""
    owners = (
        await conn.execute(
            text(
                "SELECT m.user_id, u.status FROM app.memberships m JOIN app.users u ON u.id = m.user_id "
                "WHERE m.role = 'owner' FOR UPDATE OF m"
            )
        )
    ).all()
    row = (
        await conn.execute(
            text(
                "SELECT m.role, u.status FROM app.memberships m JOIN app.users u ON u.id = m.user_id "
                "WHERE m.user_id = :uid FOR UPDATE OF m"
            ),
            {"uid": user_id},
        )
    ).one_or_none()
    if row is None:
        raise NotAMember
    return row.role, row.status, sum(1 for o in owners if o.status == "active")


async def set_role(db: AsyncEngine, tenant_id: UUID, user_id: UUID, role: str, actor: Actor) -> MemberRow:
    async with tenant_tx(db, tenant_id) as conn:
        before, status, owners = await _locked_role(conn, user_id)
        if before == "owner" and role != "owner" and status == "active" and owners <= 1:
            raise LastOwner
        if before != role:
            await conn.execute(update(Membership).where(Membership.user_id == user_id).values(role=role))
            await write_audit(
                conn,
                tenant_id,
                actor,
                "member.role_changed",
                "membership",
                str(user_id),
                before={"role": before},
                after={"role": role},
            )
        [row] = await _rows(conn, tenant_id, user_id)
    return row


async def remove(db: AsyncEngine, tenant_id: UUID, user_id: UUID, actor: Actor) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        before, status, owners = await _locked_role(conn, user_id)
        if before == "owner" and status == "active" and owners <= 1:
            raise LastOwner
        await conn.execute(delete(Membership).where(Membership.user_id == user_id))
        await write_audit(conn, tenant_id, actor, "member.removed", "membership", str(user_id), before={"role": before})
