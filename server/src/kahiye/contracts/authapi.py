from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from kahiye.contracts.common import Contract, Identifier, Locale

AuthEmail = Annotated[str, Field(max_length=320)]
AuthPassword = Annotated[str, Field(max_length=1024)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class LoginBody(Contract):
    email: AuthEmail
    password: AuthPassword


class MembershipView(Contract):
    tenant_id: UUID
    slug: str
    role: str
    status: str


class UserView(Contract):
    id: UUID
    email: str
    display_name: str | None
    is_platform_admin: bool


class Me(Contract):
    user: UserView
    memberships: list[MembershipView]


class SessionView(Contract):
    id: UUID
    current: bool
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None


class PasswordChange(Contract):
    current_password: AuthPassword
    new_password: AuthPassword


class ResetRequest(Contract):
    email: AuthEmail


class ResetConfirm(Contract):
    token: str
    new_password: AuthPassword


class InviteAccept(Contract):
    token: str
    password: AuthPassword
    display_name: DisplayName


class MemberView(Contract):
    user_id: UUID
    email: str
    display_name: str | None
    status: str
    role: str
    created_at: datetime


class InvitationCreate(Contract):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["owner", "admin", "editor", "analyst", "viewer"]


class InvitationResult(Contract):
    member: MemberView
    email_sent: bool


class MemberPatch(Contract):
    role: Literal["owner", "admin", "editor", "analyst", "viewer"]


RESERVED_TENANT_SLUGS = frozenset({"account", "admin", "api", "healthz", "invite", "login", "reset", "t"})
"""Top-level web routes: a tenant with one of these slugs would be shadowed by the page at /<slug>."""


class TenantCreate(Contract):
    slug: Identifier
    legal_name: str = Field(min_length=1, max_length=200)
    sector: Literal["bfsi", "utilities", "logistics", "govt", "other"]
    timezone: str = Field(min_length=1, max_length=64)
    default_locale: Locale
    owner_email: str = Field(min_length=3, max_length=254)

    @field_validator("slug")
    @classmethod
    def not_reserved(cls, slug: str) -> str:
        if slug in RESERVED_TENANT_SLUGS:
            raise ValueError(f"the slug {slug} is reserved")
        return slug


class TenantView(Contract):
    id: UUID
    slug: str
    legal_name: str
    status: str
    personal_data_enabled: bool


class TenantCreated(TenantView):
    owner: MemberView
    email_sent: bool


class TenantPatch(Contract):
    status: Literal["active", "suspended", "frozen"] | None = None
    personal_data_enabled: bool | None = None


class ApiKeyCreate(Contract):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1)


class ApiKeyView(Contract):
    id: UUID
    prefix: str
    name: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(Contract):
    key: ApiKeyView
    secret: str
