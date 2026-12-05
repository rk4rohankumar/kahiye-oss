from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from kahiye.api.errors import ApiError
from kahiye.core.audit import Actor
from kahiye.tenants.settings import TenantSettings

Permission = Literal[
    "config:read",
    "config:write",
    "calls:read",
    "calls:sensitive",
    "calls:write",
    "calls:test",
    "numbers:write",
    "settings:write",
    "members:read",
    "members:invite",
    "members:write",
    "api_keys:read",
    "api_keys:write",
    "audit:read",
    "contacts:read",
    "contacts:write",
    "integrations:write",
]
Role = Literal["owner", "admin", "editor", "analyst", "viewer"]

_VIEWER: frozenset[Permission] = frozenset({"config:read", "calls:read"})
_ANALYST: frozenset[Permission] = _VIEWER | frozenset[Permission]({"calls:sensitive", "contacts:read"})
_EDITOR: frozenset[Permission] = _VIEWER | frozenset[Permission](
    {"config:write", "calls:test", "contacts:read", "contacts:write"}
)
_ADMIN: frozenset[Permission] = (
    _EDITOR
    | _ANALYST
    | frozenset[Permission](
        {
            "numbers:write",
            "settings:write",
            "members:read",
            "members:invite",
            "api_keys:read",
            "api_keys:write",
            "audit:read",
            "integrations:write",
        }
    )
)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    "viewer": _VIEWER,
    "analyst": _ANALYST,
    "editor": _EDITOR,
    "admin": _ADMIN,
    "owner": _ADMIN | frozenset[Permission]({"members:write"}),
}
SCOPE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "config:write": frozenset({"config:read", "config:write"}),
    "read": frozenset({"config:read", "calls:read", "calls:sensitive", "audit:read", "contacts:read"}),
    "contacts:write": frozenset({"contacts:read", "contacts:write"}),
    "calls:write": frozenset({"calls:write"}),
    "builder:test": frozenset({"calls:test"}),
}
FROZEN_REFUSES: frozenset[Permission] = frozenset(
    {
        "config:write",
        "calls:write",
        "calls:test",
        "numbers:write",
        "settings:write",
        "members:invite",
        "members:write",
        "api_keys:write",
        "contacts:write",
        "integrations:write",
    }
)


@dataclass(frozen=True)
class Principal:
    tenant_id: UUID
    actor: Actor
    permissions: frozenset[Permission]
    role: Role | None
    tenant_status: str = "active"


def scope_missing(permission: Permission) -> ApiError:
    granting = [scope for scope, granted in SCOPE_PERMISSIONS.items() if permission in granted]
    if not granting:
        return ApiError(403, "scope_missing", "no API key scope allows this; sign in to the dashboard instead")
    return ApiError(403, "scope_missing", f"this API key lacks the {' or '.join(granting)} scope")


def require(p: Principal, permission: Permission) -> None:
    if permission not in p.permissions:
        if p.actor.kind == "api_key":
            raise scope_missing(permission)
        raise ApiError(403, "role_insufficient", f"your role does not allow {permission}")
    if p.tenant_status == "frozen" and permission in FROZEN_REFUSES:
        raise ApiError(403, "tenant_frozen", "this tenant is frozen and read-only")


def require_personal_data(p: Principal, settings: TenantSettings) -> None:
    if not settings.personal_data_enabled:
        raise ApiError(
            403,
            "personal_data_disabled",
            "Contacts and lookups are off for this workspace until its data agreement is signed. "
            "A platform admin turns them on.",
        )
