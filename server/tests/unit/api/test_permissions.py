import base64
import inspect
import json
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr

from kahiye.api.errors import ApiError
from kahiye.api.permissions import ROLE_PERMISSIONS, SCOPE_PERMISSIONS, Permission, Principal, Role, require
from kahiye.api.principal import needs
from kahiye.core.audit import Actor
from kahiye.core.settings import Settings

TENANT = UUID("00000000-0000-4000-8000-000000000001")
MUTATING: tuple[Permission, ...] = (
    "config:write",
    "calls:write",
    "numbers:write",
    "settings:write",
    "members:invite",
    "members:write",
    "api_keys:write",
    "calls:test",
    "contacts:write",
    "integrations:write",
)


def session_principal(role: Role, status: str = "active") -> Principal:
    return Principal(TENANT, Actor("user", TENANT), ROLE_PERMISSIONS[role], role, status)


def key_principal(*scopes: str, status: str = "active") -> Principal:
    granted: frozenset[Permission] = frozenset(p for scope in scopes for p in SCOPE_PERMISSIONS.get(scope, frozenset()))
    return Principal(TENANT, Actor("api_key", TENANT), granted, None, status)


def test_role_hierarchy_is_monotonic():
    p = ROLE_PERMISSIONS
    assert p["viewer"] < p["editor"] < p["admin"] < p["owner"]
    assert p["viewer"] < p["analyst"] < p["admin"]
    assert p["editor"] | p["analyst"] <= p["admin"]
    assert not p["editor"] <= p["analyst"]
    assert not p["analyst"] <= p["editor"]
    assert p["owner"] - p["admin"] == {"members:write"}


def test_viewer_cannot_read_sensitive_and_editor_cannot_manage_numbers():
    with pytest.raises(ApiError) as sensitive:
        require(session_principal("viewer"), "calls:sensitive")
    assert (sensitive.value.status, sensitive.value.code) == (403, "role_insufficient")
    with pytest.raises(ApiError) as numbers:
        require(session_principal("editor"), "numbers:write")
    assert (numbers.value.status, numbers.value.code) == (403, "role_insufficient")
    require(session_principal("analyst"), "calls:sensitive")
    require(session_principal("admin"), "numbers:write")
    assert "calls:write" not in ROLE_PERMISSIONS["owner"]


def test_read_scope_grants_no_writes():
    granted = SCOPE_PERMISSIONS["read"]
    assert granted == {"config:read", "calls:read", "calls:sensitive", "audit:read", "contacts:read"}
    for permission in MUTATING:
        assert permission not in granted
    assert SCOPE_PERMISSIONS["config:write"] == {"config:read", "config:write"}
    assert SCOPE_PERMISSIONS["calls:write"] == {"calls:write"}
    assert SCOPE_PERMISSIONS.get("compliance:write", frozenset()) == frozenset()


def test_key_refusal_is_scope_missing_and_names_the_permission():
    with pytest.raises(ApiError) as err:
        require(key_principal("read"), "config:write")
    assert (err.value.status, err.value.code) == (403, "scope_missing")
    assert err.value.message == "this API key lacks the config:write scope"


@pytest.mark.parametrize("permission", MUTATING)
def test_frozen_tenant_refuses_every_mutating_permission(permission):
    granted = ROLE_PERMISSIONS["owner"] | frozenset[Permission]({"calls:write", "contacts:write"})
    everything = Principal(TENANT, Actor("user", TENANT), granted, "owner", "frozen")
    with pytest.raises(ApiError) as err:
        require(everything, permission)
    assert (err.value.status, err.value.code) == (403, "tenant_frozen")


def test_frozen_tenant_still_reads_and_suspended_still_writes():
    require(session_principal("owner", "frozen"), "config:read")
    require(session_principal("analyst", "frozen"), "calls:sensitive")
    require(session_principal("editor", "suspended"), "config:write")


def test_permission_check_comes_before_frozen_check():
    with pytest.raises(ApiError) as err:
        require(session_principal("viewer", "frozen"), "config:write")
    assert err.value.code == "role_insufficient"


def settings_with_csrf(raw: bytes) -> Settings:
    return Settings.model_construct(env="test", csrf_key=SecretStr(base64.b64encode(raw).decode()), dev_kms_key=None)


def test_csrf_key_is_a_derived_key_distinct_from_the_configured_one():
    from kahiye.api.session import csrf_key

    raw = bytes(range(32))
    derived = csrf_key(settings_with_csrf(raw))
    assert len(derived) == 32
    assert derived != raw
    assert csrf_key(settings_with_csrf(raw)) == derived
    assert csrf_key(settings_with_csrf(bytes(range(1, 33)))) != derived


def test_csrf_key_differs_from_kms_and_token_keys_even_when_configured_equal():
    from kahiye.api.session import csrf_key

    raw = bytes(range(32))
    settings = Settings.model_construct(
        env="test",
        csrf_key=SecretStr(base64.b64encode(raw).decode()),
        dev_kms_key=SecretStr(base64.b64encode(raw).decode()),
        token_keys={1: SecretStr(base64.b64encode(raw).decode())},
    )
    assert csrf_key(settings) not in {raw}


@pytest.mark.parametrize("size", [0, 16, 31])
def test_csrf_key_shorter_than_32_bytes_is_refused(size):
    from kahiye.api.session import csrf_key

    with pytest.raises(ValueError, match="32 bytes"):
        csrf_key(settings_with_csrf(bytes(size)))


def test_csrf_key_missing_is_refused():
    from kahiye.api.session import csrf_key

    with pytest.raises(ValueError, match="32 bytes"):
        csrf_key(Settings.model_construct(env="test", csrf_key=None))


def test_scope_missing_names_the_scopes_that_grant_the_permission():
    with pytest.raises(ApiError) as read:
        require(key_principal("calls:write"), "config:read")
    assert read.value.message == "this API key lacks the config:write or read scope"
    with pytest.raises(ApiError) as sensitive:
        require(key_principal("config:write"), "calls:sensitive")
    assert sensitive.value.message == "this API key lacks the read scope"
    with pytest.raises(ApiError) as members:
        require(key_principal("read"), "members:read")
    assert (members.value.code, members.value.message) == (
        "scope_missing",
        "no API key scope allows this; sign in to the dashboard instead",
    )
    assert "members:read" not in members.value.message


def test_needs_check_is_async():
    assert inspect.iscoroutinefunction(needs("config:read"))


def test_web_permission_table_matches():
    web = json.loads((Path(__file__).resolve().parents[4] / "web/lib/permissions.json").read_text())
    assert web == {role: sorted(perms) for role, perms in ROLE_PERMISSIONS.items()}


def test_editor_and_above_can_test_call_viewer_and_analyst_cannot():
    for role in ("editor", "admin", "owner"):
        require(session_principal(role), "calls:test")
    for role in ("viewer", "analyst"):
        with pytest.raises(ApiError) as err:
            require(session_principal(role), "calls:test")
        assert (err.value.status, err.value.code) == (403, "role_insufficient")


def test_builder_test_scope_grants_only_calls_test():
    assert SCOPE_PERMISSIONS["builder:test"] == {"calls:test"}


def test_config_write_scope_cannot_test_call():
    assert "calls:test" not in SCOPE_PERMISSIONS["config:write"]
    with pytest.raises(ApiError) as err:
        require(key_principal("config:write"), "calls:test")
    assert (err.value.status, err.value.code) == (403, "scope_missing")


def test_frozen_tenant_refuses_test_calls():
    with pytest.raises(ApiError) as err:
        require(session_principal("editor", "frozen"), "calls:test")
    assert (err.value.status, err.value.code) == (403, "tenant_frozen")


def test_contacts_write_scope_grants_read_and_write():
    assert SCOPE_PERMISSIONS["contacts:write"] == {"contacts:read", "contacts:write"}
    require(key_principal("contacts:write"), "contacts:write")
    require(key_principal("read"), "contacts:read")
    with pytest.raises(ApiError) as err:
        require(key_principal("read"), "contacts:write")
    assert (err.value.code, err.value.message) == ("scope_missing", "this API key lacks the contacts:write scope")


def test_contacts_roles_editors_write_analysts_read_viewers_none():
    for role in ("editor", "admin", "owner"):
        require(session_principal(role), "contacts:write")
    require(session_principal("analyst"), "contacts:read")
    refusals: tuple[tuple[Role, Permission], ...] = (("viewer", "contacts:read"), ("analyst", "contacts:write"))
    for role, permission in refusals:
        with pytest.raises(ApiError) as err:
            require(session_principal(role), permission)
        assert err.value.code == "role_insufficient"
    assert "integrations:write" in ROLE_PERMISSIONS["admin"]
    assert "integrations:write" not in ROLE_PERMISSIONS["editor"]
