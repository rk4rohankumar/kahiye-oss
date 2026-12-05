from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

import anyio
import anyio.to_thread
import structlog
from fastapi import APIRouter, Depends, Path, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kahiye.api.calllog import bad_cursor
from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import REQUEST_ID_HEADER, ApiError, error_body, new_request_id
from kahiye.api.permissions import Permission, Principal, require_personal_data
from kahiye.api.principal import needs
from kahiye.callee.attributes import coerce_attributes
from kahiye.callee.contacts import AMBIGUOUS, AmbiguousPhone, by_key, load_defs, upsert_contact, upsert_many
from kahiye.callee.csv_import import MAX_BYTES, PHONE_HELP, CsvInvalid, parse_csv
from kahiye.contracts.contacts import (
    BulkUpsert,
    ContactAttributeDef,
    ContactPage,
    ContactUpsert,
    ContactView,
    ImportReport,
)
from kahiye.core.audit import write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import ContactAttribute, RoutingRuleRow
from kahiye.core.models.runtime import Contact
from kahiye.core.models.tenancy import Tenant
from kahiye.core.phone import normalise_phone
from kahiye.routing.catalogue import ATTRIBUTE_PREFIX
from kahiye.tenants.settings import TenantSettings

PAGE = 50
MAX_ATTRIBUTES = 100
COUNTS = ("inserted", "updated", "adopted", "merged", "rejected")
VIEW = (
    Contact.id,
    Contact.phone_e164,
    Contact.external_id,
    Contact.name,
    Contact.language,
    Contact.timezone,
    Contact.attributes,
    Contact.source,
    Contact.calls_count,
    Contact.last_called_at,
    Contact.last_outcome,
    Contact.created_at,
    Contact.updated_at,
)
UPLOAD_LIMIT = MAX_BYTES + 64 * 1024
IMPORT_PATHS = frozenset({"/v1/contacts/import", "/api/v1/contacts/import"})
logger = structlog.get_logger()
TOO_LARGE = "The file is larger than 10 MB."

Deps = Annotated[ApiDeps, Depends(api_deps)]


def gated(permission: Permission) -> Callable[..., Awaitable[Principal]]:
    async def check(deps: Deps, caller: Annotated[Principal, Depends(needs(permission))]) -> Principal:
        async with tenant_tx(deps.db, caller.tenant_id) as conn:
            stored = await conn.scalar(select(Tenant.settings))
        require_personal_data(caller, TenantSettings.model_validate(stored or {}))
        return caller

    return check


AttrReader = Annotated[Principal, Depends(gated("config:read"))]
AttrWriter = Annotated[Principal, Depends(gated("config:write"))]
Reader = Annotated[Principal, Depends(gated("contacts:read"))]
Writer = Annotated[Principal, Depends(gated("contacts:write"))]


def invalid(loc: list[str | int], message: str, kind: str) -> ApiError:
    return ApiError(422, "validation_failed", "the request is invalid", [{"loc": loc, "msg": message, "type": kind}])


class ImportSizeGuard:
    """Refuses an oversized import before the app reads, authenticates or parses the multipart body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in IMPORT_PATHS:
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isdigit() or int(length) > UPLOAD_LIMIT):
            await _too_large(scope, receive, send)
            return
        seen, exceeded, started = 0, False, False

        async def counted() -> Message:
            nonlocal seen, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > UPLOAD_LIMIT:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded(message: Message) -> None:
            # Once the app has started its response, it owns the reply: a second start would break the protocol.
            nonlocal started
            if started or not exceeded:
                started = started or message["type"] == "http.response.start"
                await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not exceeded or started:
                raise
        if exceeded and not started:
            await _too_large(scope, receive, send)


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    """The guard sits outside the request-id middleware, so it sets the header itself."""
    headers = {REQUEST_ID_HEADER: new_request_id()}
    await JSONResponse(error_body("file_too_large", TOO_LARGE), status_code=413, headers=headers)(scope, receive, send)


def _leaves(node: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        if isinstance(field := node.get("field"), str):
            yield field, node.get("value")
        for value in node.values():
            yield from _leaves(value)
    elif isinstance(node, list):
        for value in node:
            yield from _leaves(value)


def _removed(before: ContactAttributeDef, after: ContactAttributeDef | None) -> set[Any] | None:
    """None: every use of the key breaks; a set: only uses of these enum values break."""
    if after is None or after.type != before.type:
        return None
    return set(before.enum_values or ()) - set(after.enum_values or ())


def _breaks(value: Any, removed: set[Any] | None) -> bool:
    if removed is None:
        return True
    values = value if isinstance(value, list) else [value]
    return any(isinstance(v, str) and v in removed for v in values)


async def _attributes_in_use(
    conn: AsyncConnection, before: Mapping[str, ContactAttributeDef], after: Mapping[str, ContactAttributeDef]
) -> dict[str, list[str]]:
    changed = {key: _removed(d, after.get(key)) for key, d in before.items()}
    changed = {key: removed for key, removed in changed.items() if removed is None or removed}
    used: dict[str, list[str]] = {}
    if not changed:
        return used
    rules = await conn.execute(select(RoutingRuleRow.name, RoutingRuleRow.conditions).order_by(RoutingRuleRow.position))
    for rule in rules:
        for field, value in _leaves(rule.conditions):
            key = field.removeprefix(ATTRIBUTE_PREFIX)
            if field.startswith(ATTRIBUTE_PREFIX) and key in changed and _breaks(value, changed[key]):
                if rule.name not in used.setdefault(key, []):
                    used[key].append(rule.name)
    return used


def _check_attributes(body: list[ContactAttributeDef]) -> None:
    if len(body) > MAX_ATTRIBUTES:
        raise invalid(["body"], f"at most {MAX_ATTRIBUTES} attributes", "too_many_attributes")
    seen: set[str] = set()
    for index, definition in enumerate(body):
        if definition.key in seen:
            raise invalid(["body", index, "key"], f"{definition.key} is declared twice", "duplicate_key")
        seen.add(definition.key)


async def get_attributes(deps: Deps, caller: AttrReader) -> list[ContactAttributeDef]:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        return await load_defs(conn)


async def put_attributes(body: list[ContactAttributeDef], deps: Deps, caller: AttrWriter) -> list[ContactAttributeDef]:
    _check_attributes(body)
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        before = await load_defs(conn)
        if used := await _attributes_in_use(conn, by_key(before), by_key(body)):
            named = "; ".join(f"{key} (rules: {', '.join(rules)})" for key, rules in used.items())
            raise ApiError(409, "attribute_in_use", f"Routing rules use these attributes: {named}.")
        await conn.execute(delete(ContactAttribute).where(ContactAttribute.key.not_in([d.key for d in body])))
        for definition in body:
            values = definition.model_dump()
            await conn.execute(
                pg_insert(ContactAttribute)
                .values(id=new_id(), tenant_id=caller.tenant_id, **values)
                .on_conflict_do_update(index_elements=["tenant_id", "key"], set_=values)
            )
        after = await load_defs(conn)
        await write_audit(
            conn,
            caller.tenant_id,
            caller.actor,
            "contact_attributes.replaced",
            "contact_attributes",
            None,
            before={"attributes": [d.model_dump(mode="json") for d in before]},
            after={"attributes": [d.model_dump(mode="json") for d in after]},
        )
    return after


def _view(row: Any) -> ContactView:
    return ContactView.model_validate(dict(row._mapping))


async def list_contacts(
    deps: Deps,
    caller: Reader,
    phone: Annotated[str | None, Query(max_length=32)] = None,
    external_id: Annotated[str | None, Query(max_length=255)] = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> ContactPage:
    query = select(*VIEW).order_by(Contact.id).limit(PAGE + 1)
    used: dict[str, str] = {}
    if phone is not None:
        if (normalised := normalise_phone(phone)) is None:
            raise invalid(["query", "phone"], PHONE_HELP, "phone_invalid")
        used["phone"] = normalised
        query = query.where(Contact.phone_e164 == normalised)
    if external_id is not None:
        used["external_id"] = external_id
        query = query.where(Contact.external_id == external_id)
    if cursor is not None:
        try:
            query = query.where(Contact.id > UUID(cursor))
        except ValueError:
            raise bad_cursor() from None
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        rows = (await conn.execute(query)).all()
        items = [_view(row) for row in rows[:PAGE]]
        await write_audit(
            conn,
            caller.tenant_id,
            caller.actor,
            "contacts.listed",
            "contact",
            None,
            after={"filter": used, "count": len(items)},
        )
    return ContactPage(items=items, next_cursor=str(items[-1].id) if len(rows) > PAGE else None)


async def get_contact(contact_id: UUID, deps: Deps, caller: Reader) -> ContactView:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        row = (await conn.execute(select(*VIEW).where(Contact.id == contact_id))).one_or_none()
        if row is None:
            raise ApiError(404, "not_found", "no such contact")
        await write_audit(conn, caller.tenant_id, caller.actor, "contact.viewed", "contact", str(contact_id))
    return _view(row)


def counts(report: ImportReport) -> dict[str, int]:
    return {name: getattr(report, name) for name in COUNTS}


def _check_types(attributes: Mapping[str, Any], defs: Mapping[str, ContactAttributeDef]) -> None:
    dropped = [key for key in coerce_attributes(attributes, defs).dropped if key in defs]
    if dropped:
        errors = [
            {
                "loc": ["body", "attributes", key],
                "msg": f"must be a {defs[key].type} value"
                + (f" ({', '.join(defs[key].enum_values or ())})" if defs[key].type == "enum" else ""),
                "type": "attribute_type",
            }
            for key in dropped
        ]
        raise ApiError(422, "attribute_type", "an attribute does not fit its declared type", errors)


async def put_contact(
    external_id: Annotated[str, Path(min_length=1, max_length=255)],
    body: ContactUpsert,
    response: Response,
    deps: Deps,
    caller: Writer,
) -> ContactView:
    if body.external_id is not None and body.external_id != external_id:
        raise invalid(["body", "external_id"], "must match the external_id in the path", "external_id_mismatch")
    if (phone := normalise_phone(body.phone)) is None:
        raise invalid(["body", "phone"], PHONE_HELP, "phone_invalid")
    row = ContactUpsert.model_validate(body.model_dump(exclude_unset=True) | {"external_id": external_id})
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        defs = by_key(await load_defs(conn))
        _check_types(row.attributes, defs)
        try:
            outcome = await upsert_contact(conn, caller.tenant_id, row, phone=phone, source="api", defs=defs)
        except AmbiguousPhone as err:
            raise ApiError(409, "ambiguous_phone", AMBIGUOUS) from err
        except IntegrityError as err:
            raise ApiError(422, "row_conflict", "This contact could not be saved: it conflicts with another.") from err
        except DataError as err:
            raise ApiError(422, "row_invalid", "This contact could not be saved: a value is not storable.") from err
        await write_audit(
            conn,
            caller.tenant_id,
            caller.actor,
            "contacts.upserted",
            "contact",
            str(outcome.contact_id),
            after={name: int(name == outcome.action) for name in COUNTS},
        )
        stored = (await conn.execute(select(*VIEW).where(Contact.id == outcome.contact_id))).one()
    response.status_code = 201 if outcome.action == "inserted" else 200
    return _view(stored)


async def _defs(deps: ApiDeps, caller: Principal) -> dict[str, ContactAttributeDef]:
    async with tenant_tx(deps.db, caller.tenant_id) as conn:
        return by_key(await load_defs(conn))


@asynccontextmanager
async def _audited(deps: ApiDeps, caller: Principal, action: str) -> AsyncIterator[list[ImportReport]]:
    """Audits counts even when the request is cancelled or fails after some batches committed; an audit write that
    fails while another exception is in flight is logged, never raised over it."""
    done: list[ImportReport] = []
    failure: BaseException | None = None
    try:
        yield done
    except BaseException as err:
        failure = err
        raise
    finally:
        cause = "cancelled" if isinstance(failure, anyio.get_cancelled_exc_class()) else "error"
        after = counts(done[0]) if done else {"interrupted": True, "cause": cause}
        try:
            with anyio.CancelScope(shield=True):
                async with tenant_tx(deps.db, caller.tenant_id) as conn:
                    await write_audit(conn, caller.tenant_id, caller.actor, action, "contacts", None, after=after)
        except Exception:
            if failure is None:
                raise
            logger.exception("contacts_audit_failed", action=action, tenant_id=str(caller.tenant_id))


async def bulk_upsert(body: BulkUpsert, deps: Deps, caller: Writer) -> ImportReport:
    rows = list(enumerate(body.contacts, 1))
    defs = await _defs(deps, caller)
    async with _audited(deps, caller, "contacts.upserted") as done:
        done.append(await upsert_many(deps.db, caller.tenant_id, rows, source="api", defs=defs))
    return done[0]


async def import_contacts(file: UploadFile, deps: Deps, caller: Writer) -> ImportReport:
    data = await file.read(MAX_BYTES + 1)
    defs = await _defs(deps, caller)
    try:
        rows, parse_issues, ignored = await anyio.to_thread.run_sync(parse_csv, data, defs)
    except CsvInvalid as err:
        raise ApiError(413 if err.code == "file_too_large" else 422, err.code, err.message) from err
    refused = {issue.row for issue in parse_issues} - {line for line, _ in rows}
    async with _audited(deps, caller, "contacts.imported") as done:
        stored = await upsert_many(deps.db, caller.tenant_id, rows, source="csv", defs=defs)
        done.append(
            stored.model_copy(
                update={
                    "rejected": stored.rejected + len(refused),
                    "issues": sorted([*parse_issues, *stored.issues], key=lambda issue: issue.row),
                    "ignored_columns": list(dict.fromkeys([*ignored, *stored.ignored_columns])),
                }
            )
        )
    return done[0]


def mount(router: APIRouter) -> None:
    router.add_api_route("/contact-attributes", get_attributes, methods=["GET"])
    router.add_api_route("/contact-attributes", put_attributes, methods=["PUT"])
    router.add_api_route("/contacts", list_contacts, methods=["GET"])
    router.add_api_route("/contacts:bulkUpsert", bulk_upsert, methods=["POST"])
    router.add_api_route("/contacts/import", import_contacts, methods=["POST"])
    router.add_api_route("/contacts/{contact_id}", get_contact, methods=["GET"])
    router.add_api_route("/contacts/{external_id}", put_contact, methods=["PUT"])
