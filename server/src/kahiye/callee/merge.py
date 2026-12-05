import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from kahiye.callee.attributes import coerce_attributes
from kahiye.contracts import CalleeContext
from kahiye.contracts.callsetup import CalleeCandidate, LookupOutcome
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.lookup import LookupContact, LookupResponse

PLACEHOLDER_SOURCE = "unknown"
MAX_CANDIDATES = 3


@dataclass(frozen=True)
class StoredContact:
    id: UUID
    phone_e164: str
    external_id: str | None
    name: str | None
    language: str | None
    timezone: str | None
    attributes: dict[str, Any]
    source: str
    created_at: datetime
    last_called_at: datetime | None
    calls_count: int
    last_outcome: str | None


def _first_token(name: str | None) -> str | None:
    tokens = (name or "").split()
    return tokens[0] if tokens else None


class _Merger:
    def __init__(self, defs: Mapping[str, ContactAttributeDef], warnings: list[str]) -> None:
        self.defs, self.warnings = defs, warnings

    def attributes(self, raw: Mapping[str, Any], *, undeclared: bool) -> dict[str, Any]:
        coerced = coerce_attributes(raw, self.defs)
        for key in coerced.dropped:
            if (warning := f"attribute_dropped:{key}") not in self.warnings:
                self.warnings.append(warning)
        return coerced.declared | (coerced.undeclared if undeclared else {})

    def stored(self, contact: StoredContact) -> dict[str, Any]:
        return {
            "contact_id": contact.id,
            "external_id": contact.external_id,
            "name": contact.name,
            "first_name": _first_token(contact.name),
            "language": contact.language,
            "timezone": contact.timezone,
            "attributes": self.attributes(contact.attributes, undeclared=False),
        }

    def looked_up(self, contact: LookupContact, match: StoredContact | None) -> dict[str, Any]:
        base = self.stored(match) if match else {"contact_id": None, "attributes": {}}
        provided = contact.model_dump(exclude_none=True, exclude={"attributes", "first_name"})
        name = provided.get("name", base.get("name"))
        return (
            base
            | provided
            | {
                "first_name": contact.first_name or _first_token(name) or base.get("first_name"),
                "attributes": base["attributes"] | self.attributes(contact.attributes, undeclared=True),
            }
        )


def _candidate(fields: Mapping[str, Any]) -> CalleeCandidate:
    return CalleeCandidate.model_validate({key: value for key, value in fields.items() if key != "timezone"})


def merge_callee(
    *,
    phone: str | None,
    uploaded: Sequence[StoredContact],
    explicit: StoredContact | None,
    lookup: LookupResponse | None,
    outcome: LookupOutcome,
    defs: Mapping[str, ContactAttributeDef],
    policy: Literal["first", "most_recent"],
    warnings: list[str],
) -> CalleeContext:
    merger = _Merger(defs, warnings)
    real = [contact for contact in uploaded if contact.source != PLACEHOLDER_SOURCE]
    placeholder = next((contact for contact in uploaded if contact.source == PLACEHOLDER_SOURCE), None)
    known = [*([explicit] if explicit else []), *real]
    by_external = {contact.external_id: contact for contact in reversed(known) if contact.external_id}
    base: dict[str, Any] = {"phone": phone, "lookup_outcome": outcome}
    if lookup is not None:
        base["variables"] = dict(lookup.variables)
    match = lookup.contact if lookup and lookup.contact and outcome == "matched" else None
    if lookup and outcome == "ambiguous" and lookup.candidates and len(lookup.candidates) == 1:
        match, base["lookup_outcome"] = lookup.candidates[0], "matched"

    if explicit is not None:
        if match is not None and match.external_id in (None, explicit.external_id):
            return CalleeContext.model_validate(base | merger.looked_up(match, explicit) | {"source": "both"})
        if match is not None:
            warnings.append("lookup_contact_mismatch")
            base.pop("variables", None)
            base["lookup_outcome"] = "unmatched"
        return CalleeContext.model_validate(base | merger.stored(explicit) | {"source": "upload"})
    if match is not None:
        # The contact the writer will update (upsert_contact): the external_id match, else the phone's single real
        # contact without an external_id.
        stored = by_external.get(match.external_id) if match.external_id else None
        shared = [contact for contact in real if contact.external_id is None]
        if stored is None and len(shared) == 1:
            stored = shared[0]
        source = "both" if stored else "lookup"
        return CalleeContext.model_validate(base | merger.looked_up(match, stored) | {"source": source})
    if lookup and outcome == "ambiguous" and lookup.candidates and len(lookup.candidates) >= 2:
        candidates = [
            merger.looked_up(c, by_external.get(c.external_id) if c.external_id else None) for c in lookup.candidates
        ]
        return _ambiguous(base, candidates, "lookup")
    if len(real) >= 2:
        ordered = sorted(real, key=lambda c: c.created_at)
        if policy == "most_recent":
            ordered.sort(key=lambda c: -c.last_called_at.timestamp() if c.last_called_at else math.inf)
        if len(ordered) > MAX_CANDIDATES:
            warnings.append("candidates_truncated")
        return _ambiguous(base, [merger.stored(c) for c in ordered[:MAX_CANDIDATES]], "upload")
    if real:
        return CalleeContext.model_validate(base | merger.stored(real[0]) | {"source": "upload"})
    placeholder_id = placeholder.id if placeholder else None
    return CalleeContext.model_validate(base | {"source": "none", "contact_id": placeholder_id})


def _ambiguous(base: dict[str, Any], candidates: list[dict[str, Any]], source: str) -> CalleeContext:
    primary = {key: value for key, value in candidates[0].items() if key != "contact_id"}
    return CalleeContext.model_validate(
        base
        | primary
        | {"source": source, "ambiguous": True, "candidates": [_candidate(fields) for fields in candidates]}
    )
