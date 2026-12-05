from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from kahiye.callee.merge import StoredContact, merge_callee
from kahiye.contracts import CalleeContext
from kahiye.contracts.callsetup import LookupOutcome
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.lookup import LookupResponse

PHONE = "+919000000011"
DEFS = {
    "plan": ContactAttributeDef(key="plan", type="enum", enum_values=["basic", "plus"], label="Plan"),
    "visits": ContactAttributeDef(key="visits", type="number", label="Visits"),
}


def stored(n: int, *, source: str = "csv", day: int = 1, called: int | None = None, **fields: Any) -> StoredContact:
    values: dict[str, Any] = {
        "id": UUID(int=n),
        "phone_e164": PHONE,
        "external_id": f"ext-{n}",
        "name": f"Person {n} Surname",
        "language": None,
        "timezone": None,
        "attributes": {},
        "source": source,
        "created_at": datetime(2026, 1, day, tzinfo=UTC),
        "last_called_at": datetime(2026, 9, called, tzinfo=UTC) if called else None,
        "calls_count": 0,
        "last_outcome": None,
    } | fields
    return StoredContact(**values)


PLACEHOLDER = stored(99, source="unknown", external_id=None, name=None)


def merge(
    *,
    uploaded: list[StoredContact] = [],  # noqa: B006
    explicit: StoredContact | None = None,
    lookup: LookupResponse | None = None,
    outcome: LookupOutcome = "not_configured",
    policy: str = "first",
    warnings: list[str] | None = None,
) -> CalleeContext:
    return merge_callee(
        phone=PHONE,
        uploaded=uploaded,
        explicit=explicit,
        lookup=lookup,
        outcome=outcome,
        defs=DEFS,
        policy=policy,  # type: ignore[arg-type]
        warnings=[] if warnings is None else warnings,
    )


def test_placeholder_never_makes_a_phone_ambiguous():
    callee = merge(uploaded=[PLACEHOLDER, stored(1)])
    assert (callee.ambiguous, callee.source, callee.contact_id) == (False, "upload", UUID(int=1))
    assert (callee.name, callee.first_name, callee.external_id, callee.phone) == (
        "Person 1 Surname",
        "Person",
        "ext-1",
        PHONE,
    )


def test_placeholder_only_callee_is_source_none():
    callee = merge(uploaded=[PLACEHOLDER], outcome="unmatched")
    assert (callee.source, callee.contact_id, callee.ambiguous, callee.lookup_outcome) == (
        "none",
        UUID(int=99),
        False,
        "unmatched",
    )
    assert (callee.name, callee.attributes, callee.candidates) == (None, {}, [])
    assert merge().model_dump() == CalleeContext(phone=PHONE).model_dump()


def test_two_real_uploads_on_one_phone_are_ambiguous_first_policy():
    warnings: list[str] = []
    contacts = [stored(n, day=10 - n) for n in (1, 2, 3, 4)] + [PLACEHOLDER]
    callee = merge(uploaded=contacts, warnings=warnings)
    assert (callee.ambiguous, callee.source, callee.contact_id) == (True, "upload", None)
    assert [c.contact_id for c in callee.candidates] == [UUID(int=4), UUID(int=3), UUID(int=2)]
    assert (callee.name, callee.external_id) == ("Person 4 Surname", "ext-4")
    assert warnings == ["candidates_truncated"]
    pair = merge(uploaded=[stored(1, day=2), stored(2, day=1)])
    assert [c.contact_id for c in pair.candidates] == [UUID(int=2), UUID(int=1)]
    assert pair.candidates[0].first_name == "Person"


def test_most_recent_policy_orders_by_last_called():
    contacts = [stored(1, day=1, called=None), stored(2, day=2, called=5), stored(3, day=3, called=20)]
    callee = merge(uploaded=contacts, policy="most_recent")
    assert [c.contact_id for c in callee.candidates] == [UUID(int=3), UUID(int=2), UUID(int=1)]


def test_lookup_single_match_beats_ambiguous_uploads():
    lookup = LookupResponse.model_validate(
        {
            "found": True,
            "contact": {"external_id": "crm-7", "name": "Asha Verma", "attributes": {"plan": "plus", "tier": "gold"}},
            "variables": {"priority": "high"},
        }
    )
    callee = merge(uploaded=[stored(1), stored(2)], lookup=lookup, outcome="matched")
    assert (callee.ambiguous, callee.source, callee.lookup_outcome, callee.contact_id) == (
        False,
        "lookup",
        "matched",
        None,
    )
    assert (callee.name, callee.first_name, callee.external_id) == ("Asha Verma", "Asha", "crm-7")
    assert callee.attributes == {"plan": "plus", "tier": "gold"}
    assert callee.variables == {"priority": "high"}


def test_lookup_candidates_make_the_call_ambiguous():
    lookup = LookupResponse.model_validate(
        {"candidates": [{"external_id": "ext-2", "name": "Ravi Kumar"}, {"external_id": "crm-9", "name": "Meera"}]}
    )
    callee = merge(uploaded=[stored(1)], lookup=lookup, outcome="ambiguous")
    assert (callee.ambiguous, callee.source, callee.lookup_outcome, callee.contact_id) == (
        True,
        "lookup",
        "ambiguous",
        None,
    )
    assert [(c.contact_id, c.external_id, c.first_name) for c in callee.candidates] == [
        (None, "ext-2", "Ravi"),
        (None, "crm-9", "Meera"),
    ]
    named = merge(uploaded=[stored(2)], lookup=lookup, outcome="ambiguous")
    assert [c.contact_id for c in named.candidates] == [UUID(int=2), None]


def test_lookup_match_of_an_uploaded_external_id_is_source_both():
    warnings: list[str] = []
    lookup = LookupResponse.model_validate(
        {"found": True, "contact": {"external_id": "ext-2", "first_name": "Ravi", "attributes": {"visits": "x"}}}
    )
    upload = stored(2, attributes={"plan": "basic", "visits": 3})
    callee = merge(uploaded=[stored(1), upload], lookup=lookup, outcome="matched", warnings=warnings)
    assert (callee.source, callee.contact_id, callee.ambiguous) == ("both", UUID(int=2), False)
    assert (callee.name, callee.first_name) == ("Person 2 Surname", "Ravi")
    assert callee.attributes == {"plan": "basic", "visits": 3}
    assert warnings == ["attribute_dropped:visits"]


def test_explicit_outbound_contact_is_never_ambiguous():
    explicit = stored(5, attributes={"plan": "plus"})
    callee = merge(uploaded=[stored(1), stored(2), PLACEHOLDER], explicit=explicit, outcome="unmatched")
    assert (callee.ambiguous, callee.source, callee.contact_id, callee.candidates) == (
        False,
        "upload",
        UUID(int=5),
        [],
    )
    assert callee.attributes == {"plan": "plus"}
    lookup = LookupResponse.model_validate({"candidates": [{"name": "A"}, {"name": "B"}]})
    assert merge(explicit=explicit, lookup=lookup, outcome="ambiguous").ambiguous is False


def test_explicit_contact_wins_over_a_different_lookup_match():
    warnings: list[str] = []
    explicit = stored(5, attributes={"plan": "plus"})
    lookup = LookupResponse.model_validate(
        {
            "found": True,
            "contact": {"external_id": "crm-9", "name": "Other Person", "attributes": {"tier": "gold"}},
            "variables": {"priority": "high"},
        }
    )
    callee = merge(explicit=explicit, lookup=lookup, outcome="matched", warnings=warnings)
    assert (callee.lookup_outcome, callee.variables) == ("unmatched", {})
    assert (callee.source, callee.contact_id, callee.external_id, callee.name) == (
        "upload",
        UUID(int=5),
        "ext-5",
        "Person 5 Surname",
    )
    assert callee.attributes == {"plan": "plus"}
    assert warnings == ["lookup_contact_mismatch"]


def test_lookup_match_layers_on_the_explicit_contact():
    explicit = stored(5, attributes={"plan": "basic", "visits": 2})
    for external_id in ("ext-5", None):
        contact: dict[str, Any] = {"first_name": "Five", "attributes": {"plan": "plus", "tier": "gold"}}
        if external_id:
            contact["external_id"] = external_id
        lookup = LookupResponse.model_validate({"found": True, "contact": contact})
        warnings: list[str] = []
        callee = merge(explicit=explicit, lookup=lookup, outcome="matched", warnings=warnings)
        assert (callee.source, callee.contact_id, callee.external_id, callee.first_name) == (
            "both",
            UUID(int=5),
            "ext-5",
            "Five",
        )
        assert callee.attributes == {"plan": "plus", "visits": 2, "tier": "gold"}
        assert warnings == []


def test_stored_undeclared_attributes_never_surface():
    upload = stored(1, attributes={"plan": "basic", "retired_key": "STALE"})
    assert merge(uploaded=[upload]).attributes == {"plan": "basic"}
    assert merge(explicit=upload).attributes == {"plan": "basic"}
    pair = merge(uploaded=[upload, stored(2, attributes={"retired_key": "STALE"})])
    assert [c.attributes for c in pair.candidates] == [{"plan": "basic"}, {}]
    lookup = LookupResponse.model_validate(
        {"found": True, "contact": {"external_id": "ext-1", "attributes": {"tier": "gold"}}}
    )
    both = merge(uploaded=[upload], lookup=lookup, outcome="matched")
    assert both.attributes == {"plan": "basic", "tier": "gold"}


def test_single_lookup_candidate_is_a_match():
    lookup = LookupResponse.model_validate({"candidates": [{"external_id": "crm-9", "name": "Meera Shah"}]})
    callee = merge(uploaded=[stored(1), stored(2)], lookup=lookup, outcome="ambiguous")
    assert (callee.lookup_outcome, callee.ambiguous, callee.source, callee.first_name) == (
        "matched",
        False,
        "lookup",
        "Meera",
    )


def test_none_attribute_values_are_absent():
    warnings: list[str] = []
    upload = stored(1, attributes={"plan": "basic", "visits": None})
    lookup = LookupResponse.model_validate(
        {"found": True, "contact": {"external_id": "ext-1", "attributes": {"plan": None, "tier": None}}}
    )
    callee = merge(uploaded=[upload], lookup=lookup, outcome="matched", warnings=warnings)
    assert callee.attributes == {"plan": "basic"}
    assert warnings == []


def test_huge_numeric_text_is_dropped_not_raised():
    warnings: list[str] = []
    upload = stored(1, attributes={"visits": "9" * 5000})
    lookup = LookupResponse.model_validate(
        {"found": True, "contact": {"external_id": "ext-1", "attributes": {"visits": "9" * 5000}}}
    )
    callee = merge(uploaded=[upload], lookup=lookup, outcome="matched", warnings=warnings)
    assert callee.attributes == {}
    assert warnings == ["attribute_dropped:visits"]


def test_a_lookup_match_lands_on_the_phones_single_ext_less_contact():
    upload = stored(1, external_id=None, attributes={"plan": "basic", "visits": 2}, calls_count=3)
    for contact in (
        {"name": "Asha Verma", "attributes": {"plan": "plus"}},
        {"external_id": "crm-7", "name": "Asha Verma", "attributes": {"plan": "plus"}},
    ):
        lookup = LookupResponse.model_validate({"found": True, "contact": contact})
        callee = merge(uploaded=[upload], lookup=lookup, outcome="matched")
        assert (callee.source, callee.contact_id, callee.name) == ("both", UUID(int=1), "Asha Verma")
        assert callee.attributes == {"plan": "plus", "visits": 2}


def test_two_ext_less_contacts_leave_a_lookup_match_unattached():
    lookup = LookupResponse.model_validate({"found": True, "contact": {"name": "Asha Verma"}})
    callee = merge(
        uploaded=[stored(1, external_id=None), stored(2, external_id=None)], lookup=lookup, outcome="matched"
    )
    assert (callee.source, callee.contact_id) == ("lookup", None)
