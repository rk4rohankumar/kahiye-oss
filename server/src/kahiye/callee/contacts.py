from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import DateTime, case, delete, func, insert, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callee.attributes import coerce_attributes
from kahiye.callee.merge import StoredContact
from kahiye.contracts.contacts import ContactAttributeDef, ContactUpsert, ImportReport, RowIssue
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.config import ContactAttribute
from kahiye.core.models.runtime import Call, Contact
from kahiye.core.phone import normalise_phone
from kahiye.routing.types import ContactHistory

logger = structlog.get_logger()

UpsertSource = Literal["csv", "api", "lookup"]
BATCH = 500
AMBIGUOUS = "ambiguous: supply external_id"
FIELDS = ("external_id", "name", "language", "timezone")
COLUMNS = (
    Contact.id,
    Contact.phone_e164,
    Contact.external_id,
    Contact.name,
    Contact.language,
    Contact.timezone,
    Contact.attributes,
    Contact.source,
    Contact.created_at,
    Contact.last_called_at,
    Contact.calls_count,
    Contact.last_outcome,
)
LOCK = text("select pg_advisory_xact_lock(hashtextextended(cast(:tenant_id as text) || :key, 0))")

__all__ = [
    "AmbiguousPhone",
    "ContactHistory",
    "StoredContact",
    "UpsertOutcome",
    "UpsertSource",
    "by_key",
    "contact_by_external_id",
    "contacts_for_phone",
    "ensure_placeholder",
    "history",
    "load_defs",
    "lock_phone",
    "lock_rows",
    "upsert_contact",
    "upsert_many",
]

DEF_COLUMNS = (
    ContactAttribute.key,
    ContactAttribute.type,
    ContactAttribute.enum_values,
    ContactAttribute.label,
    ContactAttribute.prompt_visible,
    ContactAttribute.sensitive,
    ContactAttribute.pii,
)


async def load_defs(conn: AsyncConnection) -> list[ContactAttributeDef]:
    rows = await conn.execute(select(*DEF_COLUMNS).order_by(ContactAttribute.key))
    return [ContactAttributeDef.model_validate(dict(row._mapping)) for row in rows]


def by_key(defs: Sequence[ContactAttributeDef]) -> dict[str, ContactAttributeDef]:
    return {d.key: d for d in defs}


@dataclass
class UpsertOutcome:
    contact_id: UUID
    action: Literal["inserted", "updated", "adopted", "merged"]
    dropped: list[str] = field(default_factory=list)


class AmbiguousPhone(Exception):
    pass


async def lock_phone(conn: AsyncConnection, tenant_id: UUID, phone: str) -> None:
    await conn.execute(LOCK, {"tenant_id": str(tenant_id), "key": phone})


async def lock_rows(conn: AsyncConnection, tenant_id: UUID, rows: Sequence[tuple[str | None, str]]) -> None:
    """Lock every contact the transaction may touch: pass (external_id, phone) pairs for all of them at once.

    This is the only way to lock more than one contact. Ruling 18 order: external-id keys sorted, then
    phones sorted (the rows' phones plus the current phones of the external-id matches). Only an external-id
    match moves a phone, so once its key is held the matched phone is stable and no lock is taken out of
    order. Locking contacts one call at a time can deadlock against a concurrent import.
    """
    external_ids = sorted({external_id for external_id, _ in rows if external_id is not None})
    for external_id in external_ids:
        await conn.execute(LOCK, {"tenant_id": str(tenant_id), "key": "ext:" + external_id})
    phones = {phone for _, phone in rows}
    if external_ids:
        current = select(Contact.phone_e164).where(Contact.external_id.in_(external_ids))
        phones |= set((await conn.execute(current)).scalars())
    for phone in sorted(phones):
        await lock_phone(conn, tenant_id, phone)


async def _select(conn: AsyncConnection, *where: Any) -> list[StoredContact]:
    rows = await conn.execute(select(*COLUMNS).where(*where).order_by(Contact.created_at, Contact.id))
    return [StoredContact(**row._mapping) for row in rows]


async def contacts_for_phone(conn: AsyncConnection, phone: str) -> list[StoredContact]:
    return await _select(conn, Contact.phone_e164 == phone)


async def contact_by_external_id(conn: AsyncConnection, external_id: str) -> StoredContact | None:
    found = await _select(conn, Contact.external_id == external_id)
    return found[0] if found else None


async def history(conn: AsyncConnection, contact_id: UUID) -> ContactHistory:
    row = (
        await conn.execute(
            select(Contact.calls_count, Contact.last_called_at, Contact.last_outcome).where(Contact.id == contact_id)
        )
    ).one_or_none()
    if row is None:
        return ContactHistory(calls_count=0, last_called_at=None, last_outcome=None)
    return ContactHistory(calls_count=row.calls_count, last_called_at=row.last_called_at, last_outcome=row.last_outcome)


async def ensure_placeholder(conn: AsyncConnection, tenant_id: UUID, phone: str) -> UUID:
    await lock_phone(conn, tenant_id, phone)
    await conn.execute(
        pg_insert(Contact)
        .values(id=new_id(), tenant_id=tenant_id, phone_e164=phone, source="unknown")
        .on_conflict_do_nothing(index_elements=["tenant_id", "phone_e164"], index_where=text("source = 'unknown'"))
    )
    placeholder = select(Contact.id).where(
        Contact.tenant_id == tenant_id, Contact.phone_e164 == phone, Contact.source == "unknown"
    )
    return (await conn.execute(placeholder)).scalar_one()


def _values(
    row: ContactUpsert, defs: Mapping[str, ContactAttributeDef], stored: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    values = {name: getattr(row, name) for name in FIELDS if name in row.model_fields_set}
    attributes = {key: value for key, value in stored.items() if row.attributes.get(key, ...) is not None}
    coerced = coerce_attributes(row.attributes, defs)
    values["attributes"] = attributes | coerced.declared
    return values, [key for key in coerced.dropped if key in defs]


async def _merge(conn: AsyncConnection, tenant_id: UUID, placeholder: StoredContact, into: UUID) -> None:
    await conn.execute(
        update(Call).where(Call.tenant_id == tenant_id, Call.contact_id == placeholder.id).values(contact_id=into)
    )
    values: dict[str, Any] = {"calls_count": Contact.calls_count + placeholder.calls_count}
    if placeholder.last_called_at is not None:
        called = literal(placeholder.last_called_at, DateTime(timezone=True))
        newer = or_(Contact.last_called_at.is_(None), Contact.last_called_at < called)
        values["last_called_at"] = func.greatest(Contact.last_called_at, called)
        values["last_outcome"] = case((newer, literal(placeholder.last_outcome)), else_=Contact.last_outcome)
    await conn.execute(update(Contact).where(Contact.tenant_id == tenant_id, Contact.id == into).values(values))
    await conn.execute(delete(Contact).where(Contact.tenant_id == tenant_id, Contact.id == placeholder.id))


async def upsert_contact(
    conn: AsyncConnection,
    tenant_id: UUID,
    row: ContactUpsert,
    *,
    phone: str,
    source: UpsertSource,
    defs: Mapping[str, ContactAttributeDef],
) -> UpsertOutcome:
    await lock_rows(conn, tenant_id, [(row.external_id, phone)])
    target = await contact_by_external_id(conn, row.external_id) if row.external_id is not None else None
    on_phone = await contacts_for_phone(conn, phone)
    placeholder = next((contact for contact in on_phone if contact.source == "unknown"), None)
    if target is None:
        shared = [contact for contact in on_phone if contact.source != "unknown" and contact.external_id is None]
        if len(shared) > 1:
            raise AmbiguousPhone(AMBIGUOUS)
        target = shared[0] if shared else None

    if target is not None:
        values, dropped = _values(row, defs, target.attributes)
        await conn.execute(update(Contact).where(Contact.id == target.id).values(values | {"phone_e164": phone}))
        if placeholder is None:
            return UpsertOutcome(target.id, "updated", dropped)
        await _merge(conn, tenant_id, placeholder, target.id)
        return UpsertOutcome(target.id, "merged", dropped)

    if placeholder is not None:
        values, dropped = _values(row, defs, placeholder.attributes)
        await conn.execute(update(Contact).where(Contact.id == placeholder.id).values(values | {"source": source}))
        return UpsertOutcome(placeholder.id, "adopted", dropped)

    values, dropped = _values(row, defs, {})
    contact_id = new_id()
    await conn.execute(
        insert(Contact).values(
            values | {"id": contact_id, "tenant_id": tenant_id, "phone_e164": phone, "source": source}
        )
    )
    return UpsertOutcome(contact_id, "inserted", dropped)


async def _batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    batch: Sequence[tuple[int, ContactUpsert]],
    source: UpsertSource,
    defs: Mapping[str, ContactAttributeDef],
) -> tuple[Counter[str], list[RowIssue]]:
    counts: Counter[str] = Counter()
    issues: list[RowIssue] = []
    valid: list[tuple[int, ContactUpsert, str]] = []
    for line, row in batch:
        if (phone := normalise_phone(row.phone)) is None:
            counts["rejected"] += 1
            issues.append(RowIssue(row=line, code="phone_invalid", message="Not a phone number.", field="phone"))
        else:
            valid.append((line, row, phone))
    await lock_rows(conn, tenant_id, [(row.external_id, phone) for _, row, phone in valid])
    for line, row, phone in valid:
        try:
            async with conn.begin_nested():
                outcome = await upsert_contact(conn, tenant_id, row, phone=phone, source=source, defs=defs)
        except AmbiguousPhone:
            counts["rejected"] += 1
            issues.append(RowIssue(row=line, code="ambiguous_phone", message=AMBIGUOUS, field="external_id"))
            continue
        except (IntegrityError, DataError) as exc:
            logger.warning("contacts.row_failed", tenant_id=str(tenant_id), row=line, error=type(exc.orig).__name__)
            counts["rejected"] += 1
            code = "row_conflict" if isinstance(exc, IntegrityError) else "row_invalid"
            issues.append(RowIssue(row=line, code=code, message="This row could not be saved."))
            continue
        counts[outcome.action] += 1
        issues += [
            RowIssue(row=line, code="attribute_dropped", message=f"{key} does not fit its declared type.", field=key)
            for key in outcome.dropped
        ]
    return counts, issues


async def upsert_many(
    db: AsyncEngine,
    tenant_id: UUID,
    rows: Sequence[tuple[int, ContactUpsert]],
    *,
    source: UpsertSource,
    defs: Mapping[str, ContactAttributeDef],
) -> ImportReport:
    counts: Counter[str] = Counter()
    issues: list[RowIssue] = []
    for start in range(0, len(rows), BATCH):
        batch = rows[start : start + BATCH]
        try:
            async with tenant_tx(db, tenant_id) as conn:
                batch_counts, batch_issues = await _batch(conn, tenant_id, batch, source, defs)
        except SQLAlchemyError:
            logger.exception("contacts.batch_failed", tenant_id=str(tenant_id), first_row=batch[0][0])
            batch_counts = Counter(rejected=len(batch))
            batch_issues = [
                RowIssue(row=line, code="batch_failed", message="This batch could not be saved. Import it again.")
                for line, _ in batch
            ]
        counts.update(batch_counts)
        issues += batch_issues
    undeclared = dict.fromkeys(key for _, row in rows for key in row.attributes if key not in defs)
    return ImportReport(
        inserted=counts["inserted"],
        updated=counts["updated"],
        adopted=counts["adopted"],
        merged=counts["merged"],
        rejected=counts["rejected"],
        issues=issues,
        ignored_columns=list(undeclared),
    )
