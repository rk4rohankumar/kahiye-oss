from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.core.ids import new_id
from kahiye.core.models.tenancy import AuditLog

ActorKind = Literal["user", "api_key", "platform_admin", "system"]


@dataclass(frozen=True)
class Actor:
    kind: ActorKind
    id: UUID | None
    ip: str | None = None


SYSTEM = Actor("system", None)


async def write_audit(
    conn: AsyncConnection,
    tenant_id: UUID,
    actor: Actor,
    action: str,
    resource_type: str,
    resource_id: str | None,
    *,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> None:
    await conn.execute(
        insert(AuditLog).values(
            id=new_id(),
            tenant_id=tenant_id,
            actor_kind=actor.kind,
            actor_id=actor.id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            before=None if before is None else dict(before),
            after=None if after is None else dict(after),
            ip=actor.ip,
        )
    )
