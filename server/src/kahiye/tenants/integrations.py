import asyncio
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import structlog
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callee.conformance import ConformanceReport
from kahiye.callee.lookup import LookupTarget, auth_headers
from kahiye.contracts.integrationsapi import LookupIntegrationPut, LookupIntegrationView
from kahiye.core.audit import SYSTEM, Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms, secret_context
from kahiye.core.models.integrations import Integration
from kahiye.core.models.tenancy import Secret
from kahiye.core.secret_store import load_sealed, unseal
from kahiye.core.signing import new_secret

TEST_LOCK_KEY = "integration.lookup.test:"
TEST_LOCK = text("select pg_try_advisory_lock(hashtextextended(:key, 0))")
TEST_UNLOCK = text("select pg_advisory_unlock(hashtextextended(:key, 0))")
LOOKUP_LOCK = text("select pg_advisory_xact_lock(hashtextextended('integration.lookup:' || :tenant_id, 0))")
logger = structlog.get_logger()


async def _store_secret(
    conn: AsyncConnection,
    kms: Kms,
    tenant_id: UUID,
    *,
    purpose: Literal["webhook", "lookup"],
    value: str | None = None,
) -> tuple[UUID, str]:
    secret, secret_id = new_secret() if value is None else value, new_id()
    ciphertext, key_id = kms.encrypt(secret.encode(), secret_context(tenant_id, secret_id))
    await conn.execute(
        insert(Secret).values(
            id=secret_id,
            tenant_id=tenant_id,
            name=f"{purpose}-{secret_id}",
            purpose=purpose,
            ciphertext=ciphertext,
            kms_key_id=key_id,
        )
    )
    return secret_id, secret


async def _rotate(
    conn: AsyncConnection, kms: Kms, tenant_id: UUID, integration_id: UUID, purpose: Literal["webhook", "lookup"]
) -> str | None:
    """Prepends a new signing secret, keeps the current one as previous and deletes any older one."""
    current = await conn.scalar(
        select(Integration.signing_secret_ids).where(Integration.id == integration_id).with_for_update()
    )
    if current is None:
        return None
    secret_id, secret = await _store_secret(conn, kms, tenant_id, purpose=purpose)
    kept, dropped = current[:1], current[1:]
    await conn.execute(
        update(Integration)
        .where(Integration.id == integration_id)
        .values(signing_secret_ids=[secret_id, *kept], updated_at=func.now())
    )
    if dropped:
        await conn.execute(delete(Secret).where(Secret.id.in_(dropped)))
    return secret


async def create_webhook_integration(
    db: AsyncEngine, kms: Kms, tenant_id: UUID, *, url: str, events: list[str]
) -> tuple[UUID, str]:
    integration_id = new_id()
    async with tenant_tx(db, tenant_id) as conn:
        secret_id, secret = await _store_secret(conn, kms, tenant_id, purpose="webhook")
        await conn.execute(
            insert(Integration).values(
                id=integration_id,
                tenant_id=tenant_id,
                kind="webhook",
                url=url,
                signing_secret_ids=[secret_id],
                events=events,
            )
        )
    return integration_id, secret


async def set_webhook_url(db: AsyncEngine, tenant_id: UUID, integration_id: UUID, *, url: str) -> None:
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(
            update(Integration).where(Integration.id == integration_id).values(url=url, updated_at=func.now())
        )


async def rotate_webhook_secret(db: AsyncEngine, kms: Kms, tenant_id: UUID, integration_id: UUID) -> str:
    async with tenant_tx(db, tenant_id) as conn:
        secret = await _rotate(conn, kms, tenant_id, integration_id, "webhook")
    if secret is None:
        raise LookupError(f"integration {integration_id} does not exist")
    return secret


# The lookup integration (§7.1): one per tenant, used for calls only once enabled and conformant.

LOOKUP_COLUMNS = (
    Integration.id,
    Integration.url,
    Integration.auth,
    Integration.signing_secret_ids,
    Integration.enabled,
    Integration.conformance_passed_at,
)


@dataclass(frozen=True)
class LookupTest:
    """What "Test connection" and `contract-test --integration` send: the current secret and the stored auth."""

    integration_id: UUID
    url: str
    auth: dict[str, Any]
    signing_secret: str
    headers: dict[str, str]


def _public(url: str, auth: dict[str, Any]) -> dict[str, Any]:
    return {"url": url, "auth_type": auth.get("type", "none"), "header_name": auth.get("header_name")}


def _view(row: Any, signing_secret: str | None = None) -> LookupIntegrationView:
    return LookupIntegrationView(
        id=row.id,
        url=row.url,
        auth_type=row.auth.get("type", "none"),
        header_name=row.auth.get("header_name"),
        enabled=row.enabled,
        conformance_passed_at=row.conformance_passed_at,
        signing_secret=signing_secret,
    )


async def _lookup_row(conn: AsyncConnection, *, lock: bool = False) -> Any:
    query = select(*LOOKUP_COLUMNS).where(Integration.kind == "lookup")
    return (await conn.execute(query.with_for_update() if lock else query)).one_or_none()


class TokenRequired(Exception):
    """A bearer/header PUT without a token, while no token of that auth type is stored to keep."""


def _origin(url: str) -> tuple[str, str | None, int]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.hostname, parts.port or 443


def _check_token(row: Any, body: LookupIntegrationPut) -> None:
    """A blank token keeps the stored one only for the same auth type and the same origin (scheme, host, port),
    so a stored token is never redirected to another host."""
    if body.auth.type == "none" or body.auth.token is not None:
        return
    if row is None or row.auth.get("type") != body.auth.type or not row.auth.get("secret_id"):
        raise TokenRequired
    if _origin(row.url) != _origin(body.url):
        raise TokenRequired


def _auth_secret_ids(auth: dict[str, Any]) -> list[UUID]:
    secret_id = auth.get("secret_id")
    return [UUID(secret_id)] if secret_id else []


async def _stored_token(conn: AsyncConnection, kms: Kms, tenant_id: UUID, auth: dict[str, Any]) -> str | None:
    try:
        sealed = await load_sealed(conn, _auth_secret_ids(auth))
    except KeyError:
        return None
    return await asyncio.to_thread(unseal, kms, tenant_id, sealed[0]) if sealed else None


async def _auth_changed(
    conn: AsyncConnection, kms: Kms, tenant_id: UUID, stored: dict[str, Any], body: LookupIntegrationPut
) -> bool:
    if (stored.get("type", "none"), stored.get("header_name")) != (body.auth.type, body.auth.header_name):
        return True
    if body.auth.token is None:
        return False
    token = await _stored_token(conn, kms, tenant_id, stored)
    return token is None or not hmac.compare_digest(token.encode(), body.auth.token.encode())


async def _store_auth(conn: AsyncConnection, kms: Kms, tenant_id: UUID, body: LookupIntegrationPut) -> dict[str, Any]:
    auth: dict[str, Any] = {"type": body.auth.type, "header_name": body.auth.header_name, "secret_id": None}
    if body.auth.token is not None:
        secret_id, _ = await _store_secret(conn, kms, tenant_id, purpose="lookup", value=body.auth.token)
        auth["secret_id"] = str(secret_id)
    return auth


async def put_lookup(
    db: AsyncEngine, kms: Kms, tenant_id: UUID, actor: Actor, body: LookupIntegrationPut
) -> tuple[LookupIntegrationView, bool]:
    """Creates (the signing secret is returned this once) or updates; a URL or auth change disables the
    integration until it passes conformance again. An unchanged PUT changes nothing. A bearer/header PUT
    without a token keeps the stored token of the same type, else raises `TokenRequired`."""
    async with tenant_tx(db, tenant_id) as conn:
        await conn.execute(LOOKUP_LOCK, {"tenant_id": str(tenant_id)})
        row = await _lookup_row(conn, lock=True)
        _check_token(row, body)
        if row is None:
            secret_id, secret = await _store_secret(conn, kms, tenant_id, purpose="lookup")
            auth = await _store_auth(conn, kms, tenant_id, body)
            await conn.execute(
                insert(Integration).values(
                    id=new_id(),
                    tenant_id=tenant_id,
                    kind="lookup",
                    url=body.url,
                    auth=auth,
                    signing_secret_ids=[secret_id],
                    enabled=False,
                )
            )
            created = await _lookup_row(conn)
            await write_audit(
                conn,
                tenant_id,
                actor,
                "integration.lookup.created",
                "integration",
                str(created.id),
                after=_public(body.url, auth),
            )
            return _view(created, secret), True
        auth_changed = await _auth_changed(conn, kms, tenant_id, row.auth, body)
        if not auth_changed and row.url == body.url:
            return _view(row), False
        auth, token_changed = row.auth, False
        if auth_changed and body.auth.token is None and body.auth.type != "none":
            auth = row.auth | {"header_name": body.auth.header_name}
        elif auth_changed:
            await conn.execute(delete(Secret).where(Secret.id.in_(_auth_secret_ids(row.auth))))
            auth = await _store_auth(conn, kms, tenant_id, body)
            token_changed = auth["secret_id"] is not None
        after = _public(body.url, auth) | ({"auth_token_changed": True} if token_changed else {})
        await conn.execute(
            update(Integration)
            .where(Integration.id == row.id)
            .values(url=body.url, auth=auth, enabled=False, conformance_passed_at=None, updated_at=func.now())
        )
        await write_audit(
            conn,
            tenant_id,
            actor,
            "integration.lookup.updated",
            "integration",
            str(row.id),
            before=_public(row.url, row.auth),
            after=after,
        )
        return _view(await _lookup_row(conn)), False


async def get_lookup(db: AsyncEngine, tenant_id: UUID) -> LookupIntegrationView | None:
    async with tenant_tx(db, tenant_id) as conn:
        row = await _lookup_row(conn)
    return None if row is None else _view(row)


async def delete_lookup(db: AsyncEngine, tenant_id: UUID, actor: Actor) -> bool:
    async with tenant_tx(db, tenant_id) as conn:
        row = await _lookup_row(conn, lock=True)
        if row is None:
            return False
        await conn.execute(delete(Integration).where(Integration.id == row.id))
        secret_ids = [*row.signing_secret_ids, *_auth_secret_ids(row.auth)]
        await conn.execute(delete(Secret).where(Secret.id.in_(secret_ids)))
        await write_audit(
            conn,
            tenant_id,
            actor,
            "integration.lookup.deleted",
            "integration",
            str(row.id),
            before=_public(row.url, row.auth),
        )
    return True


async def rotate_lookup_secret(
    db: AsyncEngine, kms: Kms, tenant_id: UUID, actor: Actor
) -> LookupIntegrationView | None:
    """The new secret signs; the previous one is still sent, so the tenant can switch without downtime."""
    async with tenant_tx(db, tenant_id) as conn:
        row = await _lookup_row(conn, lock=True)
        if row is None:
            return None
        secret = await _rotate(conn, kms, tenant_id, row.id, "lookup")
        await write_audit(conn, tenant_id, actor, "integration.lookup.secret_rotated", "integration", str(row.id))
        return _view(await _lookup_row(conn), secret)


async def load_lookup_test(
    db: AsyncEngine, kms: Kms, tenant_id: UUID, integration_id: UUID | None = None
) -> LookupTest | None:
    async with tenant_tx(db, tenant_id) as conn:
        row = await _lookup_row(conn)
        if row is None or (integration_id is not None and row.id != integration_id) or not row.signing_secret_ids:
            return None
        try:
            [sealed] = await load_sealed(conn, row.signing_secret_ids[:1])
        except KeyError as err:
            logger.warning("lookup_secret_missing", integration_id=str(row.id), secret_id=str(err.args[0]))
            return None
        token = await _stored_token(conn, kms, tenant_id, row.auth)
    secret = await asyncio.to_thread(unseal, kms, tenant_id, sealed)
    headers = auth_headers(row.auth.get("type", "none"), row.auth.get("header_name"), token)
    return LookupTest(row.id, row.url, dict(row.auth), secret, headers)


@asynccontextmanager
async def lookup_test_slot(db: AsyncEngine, tenant_id: UUID) -> AsyncIterator[bool]:
    """Yields False when another "Test connection" for this tenant holds the slot. A session-level lock on its own
    connection, since a test outlasts idle_in_transaction_session_timeout; a failed unlock discards the connection."""
    key = {"key": f"{TEST_LOCK_KEY}{tenant_id}"}
    async with db.connect() as conn:
        held = bool(await conn.scalar(TEST_LOCK, key))
        await conn.commit()
        try:
            yield held
        finally:
            if held:
                try:
                    await conn.execute(TEST_UNLOCK, key)
                    await conn.commit()
                except BaseException:
                    await conn.invalidate()
                    raise


async def mark_conformance(
    db: AsyncEngine,
    tenant_id: UUID,
    integration_id: UUID,
    report: ConformanceReport,
    *,
    actor: Actor = SYSTEM,
    tested: LookupTest | None = None,
) -> None:
    """A pass sets conformance_passed_at and enables the integration; a failure only records the test, so a live
    integration stays enabled (after a rotation tests fail until the tenant updates, while live traffic still
    verifies against both secrets). With `tested`, a row whose URL or auth changed while the suite ran is left
    alone, so a pass never enables an untested endpoint."""
    where = [Integration.id == integration_id, Integration.kind == "lookup"]
    if tested is not None:
        where += [Integration.url == tested.url, Integration.auth == tested.auth]
    if report.passed:
        values = {"enabled": True, "conformance_passed_at": func.now(), "updated_at": func.now()}
        query: Any = update(Integration).where(*where).values(**values).returning(Integration.id)
    else:
        query = select(Integration.id).where(*where)
    async with tenant_tx(db, tenant_id) as conn:
        if (await conn.execute(query)).first() is None:
            return
        after: dict[str, Any] = {"passed": report.passed, "failed": [c.name for c in report.cases if not c.passed]}
        if report.error is not None:
            after["error"] = report.error
        await write_audit(
            conn, tenant_id, actor, "integration.lookup.tested", "integration", str(integration_id), after=after
        )


async def load_lookup_target(conn: AsyncConnection) -> LookupTarget | None:
    """The tenant's lookup target, read in the caller's tenant transaction; None unless enabled and conformant."""
    row = (
        await conn.execute(
            select(*LOOKUP_COLUMNS).where(
                Integration.kind == "lookup",
                Integration.enabled.is_(True),
                Integration.conformance_passed_at.is_not(None),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    try:
        signing = await load_sealed(conn, row.signing_secret_ids)
        auth = await load_sealed(conn, _auth_secret_ids(row.auth))
    except KeyError as err:
        logger.warning("lookup_secret_missing", integration_id=str(row.id), secret_id=str(err.args[0]))
        return None
    return LookupTarget(
        integration_id=row.id,
        url=row.url,
        signing_secrets=signing,
        auth_type=row.auth.get("type", "none"),
        header_name=row.auth.get("header_name"),
        auth_secret=auth[0] if auth else None,
    )
