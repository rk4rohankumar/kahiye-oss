"""resolve_callee(): contacts and the tenant lookup in parallel, merged (§7.4), persisted unless a dry run (§7.3)."""

import asyncio
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

import structlog
from pydantic import ValidationError
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callee.contacts import (
    AmbiguousPhone,
    contact_by_external_id,
    contacts_for_phone,
    ensure_placeholder,
    lock_rows,
    upsert_contact,
)
from kahiye.callee.lookup import LookupClient, LookupResult, LookupTarget, new_request_id
from kahiye.callee.merge import PLACEHOLDER_SOURCE, StoredContact, merge_callee
from kahiye.contracts import CalleeContext, CallSetupInputs
from kahiye.contracts.callsetup import LookupTrace
from kahiye.contracts.contacts import ContactAttributeDef, ContactUpsert
from kahiye.contracts.lookup import LOOKUP_VERSION, LookupContact, LookupRequest, LookupRouting
from kahiye.core.db import fail_fast_tenant_tx, tenant_tx
from kahiye.routing.types import ContactHistory

INBOUND_BUDGET_MS = 1500
INBOUND_CONNECT_MS = 500
INBOUND_DEADLINE_S = 1.5
RETRY_BACKOFF_MS = 300
DROPPED = "attribute_dropped:"
logger = structlog.get_logger()


@dataclass
class ResolvedCallee:
    callee: CalleeContext
    history: ContactHistory | None
    lookup: LookupTrace
    override: LookupRouting | None
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LookupBudget:
    budget_ms: int
    connect_ms: int | None
    retries: int
    total_s: float


def lookup_budget(inputs: CallSetupInputs, *, dry_run: bool) -> LookupBudget:
    """Inbound answers: min(limit, 1500) ms, 500 ms connect, no retry, all of it inside 1.5 s of prepare's start
    (Ruling 9). Everything else (outbound dial, preview): the caller's per-attempt budget and retries."""
    if inputs.direction == "inbound" and not dry_run:
        return LookupBudget(min(inputs.lookup_budget_ms, INBOUND_BUDGET_MS), INBOUND_CONNECT_MS, 0, INBOUND_DEADLINE_S)
    retries = inputs.retries
    total_ms = inputs.lookup_budget_ms * (retries + 1) + RETRY_BACKOFF_MS * retries
    return LookupBudget(inputs.lookup_budget_ms, None, retries, total_ms / 1000)


def callee_phone(inputs: CallSetupInputs) -> str | None:
    match inputs.direction:
        case "inbound":
            return inputs.from_e164
        case "outbound":
            return inputs.to_e164
        case _:
            return None


def _request(inputs: CallSetupInputs, phone: str, external_id: str | None) -> LookupRequest:
    return LookupRequest.model_validate(
        {
            "version": LOOKUP_VERSION,
            "request_id": new_request_id(),
            "call": {
                "id": inputs.call_id,
                "direction": inputs.direction,
                "from": inputs.from_e164,
                "to": inputs.to_e164,
                "number_id": inputs.phone_number_id,
                "is_test": inputs.is_test,
            },
            "contact": {"phone": phone, "external_id": external_id, "contact_id": None},
        }
    )


def _history(contact_id: UUID | None, stored: Sequence[StoredContact]) -> ContactHistory | None:
    """History of the primary contact as read before any write, so a preview and the live call see the same facts."""
    found = next((c for c in stored if c.id == contact_id), None) if contact_id is not None else None
    if found is None:
        return None
    return ContactHistory(
        calls_count=found.calls_count, last_called_at=found.last_called_at, last_outcome=found.last_outcome
    )


def _primary_id(callee: CalleeContext) -> UUID | None:
    if callee.ambiguous and callee.candidates:
        return callee.candidates[0].contact_id
    return callee.contact_id


def _looked_up(callee: CalleeContext, result: LookupResult | None) -> list[LookupContact]:
    """The lookup contacts the merge used, in candidate order: the match, or every candidate when ambiguous."""
    response = result.response if result is not None else None
    if response is None or callee.source not in ("lookup", "both"):
        return []
    if callee.ambiguous:
        return list(response.candidates or [])
    match = response.contact or (response.candidates[0] if response.candidates else None)
    return [match] if match is not None else []


def _upsert_row(
    contact: LookupContact, phone: str, external_id: str | None, defs: Mapping[str, object]
) -> ContactUpsert:
    """LookupContact → ContactUpsert: only fields the lookup sent, declared attributes only (§7.4)."""
    fields = contact.model_dump(exclude_none=True, include={"name", "language", "timezone"})
    if external_id is not None:
        fields["external_id"] = external_id
    attributes = {key: value for key, value in contact.attributes.items() if key in defs}
    return ContactUpsert.model_validate({"phone": phone, "attributes": attributes} | fields)


async def _persist(
    conn: AsyncConnection,
    tenant_id: UUID,
    phone: str,
    callee: CalleeContext,
    looked_up: Sequence[LookupContact],
    defs: Mapping[str, ContactAttributeDef],
    warnings: list[str],
) -> CalleeContext:
    if looked_up:
        rows: list[ContactUpsert | None] = []
        for contact in looked_up:
            external_id = contact.external_id or (None if callee.ambiguous else callee.external_id)
            if callee.ambiguous and external_id is None:
                # Only an external id tells shared-phone candidates apart; stored by phone they would merge.
                rows.append(None)
                continue
            try:
                rows.append(_upsert_row(contact, phone, external_id, defs))
            except ValidationError:
                rows.append(None)
        await lock_rows(conn, tenant_id, [(row.external_id, phone) for row in rows if row is not None])
        ids: list[UUID | None] = []
        for row in rows:
            if row is None:
                ids.append(None)
                continue
            try:
                async with conn.begin_nested():
                    outcome = await upsert_contact(conn, tenant_id, row, phone=phone, source="lookup", defs=defs)
                ids.append(outcome.contact_id)
            except (AmbiguousPhone, IntegrityError, DataError) as err:
                logger.warning("lookup_contact_not_stored", tenant_id=str(tenant_id), error=type(err).__name__)
                ids.append(None)
        if callee.ambiguous:
            ids = [None if contact_id is not None and ids.count(contact_id) > 1 else contact_id for contact_id in ids]
        if None in ids:
            warnings.append("lookup_contact_not_stored")
        if callee.ambiguous:
            candidates = [c.model_copy(update={"contact_id": i}) for c, i in zip(callee.candidates, ids, strict=False)]
            return callee.model_copy(update={"candidates": candidates})
        return callee.model_copy(update={"contact_id": ids[0]})
    if callee.source != "none":
        return callee
    await lock_rows(conn, tenant_id, [(None, phone)])
    if any(c.source != PLACEHOLDER_SOURCE for c in await contacts_for_phone(conn, phone)):
        return callee.model_copy(update={"contact_id": None})
    return callee.model_copy(update={"contact_id": await ensure_placeholder(conn, tenant_id, phone)})


def _bindable(callee: CalleeContext, warnings: list[str]) -> CalleeContext:
    """A persisted call never fails over a contact write: an ambiguous callee whose candidates could not all be
    stored (unstored candidates cannot be bound, Ruling 15) goes ahead as an unknown caller, with nothing of any
    candidate in it and no lookup `variables` (§8.5: unknown callers never get callee-scoped context)."""
    if callee.ambiguous and any(c.contact_id is None for c in callee.candidates):
        warnings.append("candidates_not_stored")
        return CalleeContext(source="none", phone=callee.phone, lookup_outcome=callee.lookup_outcome)
    return callee


async def resolve_callee(
    db: AsyncEngine,
    inputs: CallSetupInputs,
    *,
    lookup: LookupClient | None,
    target: LookupTarget | None,
    defs: Mapping[str, ContactAttributeDef],
    policy: Literal["first", "most_recent"],
    personal_data: bool,
    hang: bool,
    dry_run: bool,
    deadline: float,
    write_by: float | None = None,
    write_s: float | None = None,
) -> ResolvedCallee:
    """`deadline` bounds the lookup (the client's clock); `write_by` bounds the contact writes (the loop's clock),
    or `write_s` bounds them from when they start."""
    phone = callee_phone(inputs)
    if not personal_data or phone is None:
        return ResolvedCallee(CalleeContext(), None, LookupTrace(outcome="not_configured"), None)
    tenant_id, warnings = inputs.tenant_id, []
    external_id = inputs.request.contact_external_id if inputs.request is not None else None
    budget = lookup_budget(inputs, dry_run=dry_run)

    async def read() -> tuple[list[StoredContact], StoredContact | None]:
        async with tenant_tx(db, tenant_id) as conn:
            uploaded = await contacts_for_phone(conn, phone)
            explicit = await contact_by_external_id(conn, external_id) if external_id is not None else None
        return uploaded, explicit

    async def ask() -> LookupResult | None:
        if lookup is None:
            return None
        return await lookup.lookup(
            tenant_id,
            target,
            _request(inputs, phone, external_id),
            budget_ms=budget.budget_ms,
            connect_ms=budget.connect_ms,
            retries=budget.retries,
            deadline=deadline,
            hang=hang,
        )

    try:
        async with asyncio.TaskGroup() as group:
            reading, asking = group.create_task(read()), group.create_task(ask())
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    uploaded, explicit = reading.result()
    result = asking.result()
    if result is None and dry_run and target is not None:
        warnings.append("lookup_skipped_in_preview")
    outcome = result.outcome if result is not None else "not_configured"
    trace = result.trace if result is not None else LookupTrace(outcome="not_configured")
    response = result.response if result is not None else None
    callee = merge_callee(
        phone=phone,
        uploaded=uploaded,
        explicit=explicit,
        lookup=response,
        outcome=outcome,
        defs=defs,
        policy=policy,
        warnings=warnings,
    )
    if response is not None:
        dropped = [w.removeprefix(DROPPED) for w in warnings if w.startswith(DROPPED)]
        trace = trace.model_copy(update={"dropped_attributes": dropped})
    override = response.routing if response is not None and callee.lookup_outcome != "unmatched" else None
    history = _history(_primary_id(callee), [*uploaded, *([explicit] if explicit else [])])
    if not dry_run:
        looked_up = _looked_up(callee, result)
        callee = await _persisted(db, inputs, phone, callee, looked_up, defs, warnings, write_by, write_s)
    return ResolvedCallee(callee, history, trace, override, warnings)


def _tx(db: AsyncEngine, inputs: CallSetupInputs) -> AbstractAsyncContextManager[AsyncConnection]:
    """The answer path never waits on a busy phone lock: its writes run fail-fast (§6.1)."""
    return (
        fail_fast_tenant_tx(db, inputs.tenant_id) if inputs.direction == "inbound" else tenant_tx(db, inputs.tenant_id)
    )


async def _persisted(
    db: AsyncEngine,
    inputs: CallSetupInputs,
    phone: str,
    callee: CalleeContext,
    looked_up: Sequence[LookupContact],
    defs: Mapping[str, ContactAttributeDef],
    warnings: list[str],
    write_by: float | None,
    write_s: float | None = None,
) -> CalleeContext:
    if write_by is None and write_s is not None:
        write_by = asyncio.get_running_loop().time() + write_s
    try:
        async with asyncio.timeout_at(write_by), _tx(db, inputs) as conn:
            callee = await _persist(conn, inputs.tenant_id, phone, callee, looked_up, defs, warnings)
    except (SQLAlchemyError, TimeoutError) as err:
        logger.warning("contact_persist_failed", call_id=str(inputs.call_id), error=type(err).__name__)
        warnings.append("contact_persist_failed")
        callee = callee.model_copy(update={"contact_id": None})
    return _bindable(callee, warnings)
