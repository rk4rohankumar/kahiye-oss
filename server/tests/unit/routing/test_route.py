from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kahiye.contracts.callsetup import CalleeCandidate, CalleeContext, LookupTrace
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.hashing import canonical_hash
from kahiye.contracts.lookup import LookupRouting
from kahiye.contracts.routing import RoutingRule
from kahiye.routing.conditions import evaluate
from kahiye.routing.route import RequestRefused, RoutingImpossible, facts_for, route, route_candidates
from kahiye.routing.types import AgentFacts, ContactHistory, PersonaFacts, RouteInputs, RoutingCatalog

NOW = datetime(2026, 10, 24, 3, 30, tzinfo=UTC)

DEFAULT_PERSONA = uuid4()
HINDI_ONLY_PERSONA = uuid4()
BOTH_LANG_PERSONA = uuid4()
DRAFT_PERSONA = uuid4()

DEFAULT = uuid4()
CHECKIN = uuid4()
OUT_ONLY = uuid4()
IN_ONLY = uuid4()
DRAFT = uuid4()
LINE = uuid4()

LANGS = ("hi-IN", "en-IN")


def _agent(agent_id: UUID, slug: str, directions: set[str], published: bool = True) -> AgentFacts:
    version = uuid4() if published else None
    return AgentFacts(agent_id, slug, version, frozenset(directions), DEFAULT_PERSONA, LANGS, "hi-IN")


BOTH = {"inbound", "outbound"}
AGENTS = {
    DEFAULT: _agent(DEFAULT, "starter", BOTH),
    CHECKIN: _agent(CHECKIN, "checkin", BOTH),
    OUT_ONLY: _agent(OUT_ONLY, "collections", {"outbound"}),
    IN_ONLY: _agent(IN_ONLY, "helpdesk", {"inbound"}),
    DRAFT: _agent(DRAFT, "draft", BOTH, published=False),
    LINE: _agent(LINE, "line", {"inbound"}),
}
PERSONAS = {
    DEFAULT_PERSONA: PersonaFacts(DEFAULT_PERSONA, "asha", uuid4(), frozenset(LANGS)),
    HINDI_ONLY_PERSONA: PersonaFacts(HINDI_ONLY_PERSONA, "meera", uuid4(), frozenset({"hi-IN"})),
    BOTH_LANG_PERSONA: PersonaFacts(BOTH_LANG_PERSONA, "ravi", uuid4(), frozenset(LANGS)),
    DRAFT_PERSONA: PersonaFacts(DRAFT_PERSONA, "draftp", None, frozenset(LANGS)),
}
ATTRS = {
    "segment": ContactAttributeDef(key="segment", type="string", label="Segment"),
    "dob": ContactAttributeDef(key="dob", type="date", label="Date of birth", pii=True),
    "due_on": ContactAttributeDef(key="due_on", type="date", label="Due on"),
}


def rule(conditions: dict[str, Any], agent_id: UUID = CHECKIN, **kw: Any) -> RoutingRule:
    body = {"id": uuid4(), "name": f"r{uuid4().hex[:6]}", "conditions": conditions, "agent_id": agent_id, **kw}
    return RoutingRule.model_validate(body)


PREMIUM = {"field": "callee.attributes.segment", "op": "eq", "value": "premium"}
FOUND = {"field": "callee.found", "op": "eq", "value": True}


def catalog(*rules: RoutingRule, default: UUID = DEFAULT, tz: str = "UTC") -> RoutingCatalog:
    return RoutingCatalog(
        ruleset_version=3,
        rules=tuple(rules),
        agents=AGENTS,
        personas=PERSONAS,
        tenant_default_agent_id=default,
        attrs=ATTRS,
        tenant_timezone=tz,
    )


def callee(**kw: Any) -> CalleeContext:
    base: dict[str, Any] = {"source": "upload", "contact_id": uuid4(), "phone": "+919000000001", "language": "hi-IN"}
    return CalleeContext.model_validate({**base, **kw})


def inputs(
    direction: Literal["inbound", "outbound", "web"] = "inbound", c: CalleeContext | None = None, **kw: Any
) -> RouteInputs:
    base: dict[str, Any] = {
        "direction": direction,
        "number_e164": "+919000000010",
        "number_default_agent_id": None,
        "campaign": None,
        "now": NOW,
        "callee": c if c is not None else callee(),
        "history": None,
        "lookup": None,
        "override": None,
        "explicit_agent_id": None,
        "explicit_persona_id": None,
    }
    return RouteInputs(**{**base, **kw})


def test_explicit_agent_wins_rank_1() -> None:
    cat = catalog(rule(FOUND))
    result = route(
        inputs(
            explicit_agent_id=IN_ONLY,
            explicit_persona_id=BOTH_LANG_PERSONA,
            override=LookupRouting(agent="checkin"),
        ),
        cat,
    )
    chosen = result.decision.chosen
    assert (chosen.rank, chosen.source) == (1, "request")
    assert result.agent_id == IN_ONLY
    assert result.persona_id == BOTH_LANG_PERSONA
    assert chosen.agent_version_id == AGENTS[IN_ONLY].version_id
    assert chosen.persona_version_id == PERSONAS[BOTH_LANG_PERSONA].version_id
    assert result.decision.rules == []


def test_explicit_persona_without_agent_is_ignored() -> None:
    result = route(inputs(explicit_persona_id=BOTH_LANG_PERSONA), catalog())
    assert result.decision.chosen.rank == 5
    assert result.persona_id == DEFAULT_PERSONA
    assert "persona_without_agent" in result.decision.warnings


@pytest.mark.parametrize(
    ("agent_id", "persona_id", "code"),
    [
        (DRAFT, None, "request_agent_not_published"),
        (uuid4(), None, "request_agent_unknown"),
        (CHECKIN, DRAFT_PERSONA, "request_persona_not_published"),
        (CHECKIN, uuid4(), "request_persona_not_published"),
    ],
)
def test_unrunnable_explicit_request_is_refused(agent_id: UUID, persona_id: UUID | None, code: str) -> None:
    with pytest.raises(RequestRefused) as refused:
        route(inputs("outbound", explicit_agent_id=agent_id, explicit_persona_id=persona_id), catalog(rule(FOUND)))
    assert refused.value.code == code


def test_draft_request_runs_unpublished_agent_and_persona_at_rank_1() -> None:
    result = route(
        inputs("web", explicit_agent_id=DRAFT, explicit_persona_id=DRAFT_PERSONA, explicit_agent_draft=True),
        catalog(),
    )
    assert (result.decision.chosen.rank, result.agent_id, result.persona_id) == (1, DRAFT, DRAFT_PERSONA)
    assert result.decision.chosen.agent_version_id is None


def test_draft_request_with_unknown_agent_falls_through_with_warning() -> None:
    result = route(inputs("web", explicit_agent_id=uuid4(), explicit_agent_draft=True), catalog())
    assert result.decision.chosen.rank == 5
    assert "request_agent_unknown" in result.decision.warnings


def test_non_finite_and_odd_lookup_attributes_never_break_route() -> None:
    c = CalleeContext.model_validate_json(
        '{"source":"lookup","attributes":{"x":NaN,"y":Infinity,"segment":"premium","n":{"a":[1,NaN,"b"]}}}'
    )
    c = c.model_copy(update={"attributes": {**c.attributes, "obj": object(), "raw": b"\x00", "s": {1, 2}}})
    facts = facts_for(inputs(c=c), catalog())
    assert "callee.attributes.x" not in facts
    assert "callee.attributes.y" not in facts
    assert "callee.attributes.obj" not in facts
    assert "callee.attributes.raw" not in facts
    assert "callee.attributes.s" not in facts
    assert facts["callee.attributes.n"] == {"a": [1, "b"]}
    result = route(inputs(c=c), catalog(rule(PREMIUM, agent_id=IN_ONLY)))
    assert (result.decision.chosen.rank, result.agent_id) == (3, IN_ONLY)


def test_naive_last_called_at_is_treated_as_utc() -> None:
    history = ContactHistory(calls_count=1, last_called_at=datetime(2026, 10, 21, 3, 0), last_outcome=None)
    assert facts_for(inputs(history=history), catalog())["contact.days_since_last_call"] == 3


def test_lookup_override_beats_rules_rank_2() -> None:
    cat = catalog(rule(FOUND, agent_id=IN_ONLY))
    result = route(inputs(override=LookupRouting(agent="checkin", persona="ravi")), cat)
    chosen = result.decision.chosen
    assert (chosen.rank, chosen.source) == (2, "lookup_override")
    assert (result.agent_id, result.persona_id) == (CHECKIN, BOTH_LANG_PERSONA)
    assert result.decision.override is not None
    assert result.decision.override.applied is True
    assert result.decision.override.requested == {"agent": "checkin", "persona": "ravi"}
    assert result.decision.rules == []


def test_unknown_override_slug_is_rejected_and_traced() -> None:
    cat = catalog(rule(FOUND))
    result = route(inputs(override=LookupRouting(agent="nobody")), cat)
    override = result.decision.override
    assert override is not None
    assert (override.applied, override.rejected_reason) == (False, "unknown_agent")
    assert "override_rejected" in result.decision.warnings
    assert result.decision.chosen.rank == 3


def test_unpublished_override_agent_is_rejected() -> None:
    result = route(inputs(override=LookupRouting(agent="draft")), catalog())
    assert result.decision.override is not None
    assert result.decision.override.rejected_reason == "agent_not_published"
    assert result.decision.chosen.rank == 5


def test_override_agent_without_direction_is_rejected() -> None:
    result = route(inputs("inbound", override=LookupRouting(agent="collections")), catalog())
    override = result.decision.override
    assert override is not None
    assert (override.applied, override.rejected_reason) == (False, "direction_not_allowed")
    assert "override_rejected" in result.decision.warnings
    assert (result.decision.chosen.rank, result.agent_id) == (5, DEFAULT)


def test_override_persona_without_agent_is_not_applied() -> None:
    result = route(inputs(override=LookupRouting(persona="ravi")), catalog())
    override = result.decision.override
    assert override is not None
    assert (override.applied, override.rejected_reason) == (False, "persona_without_agent")
    assert result.persona_id == DEFAULT_PERSONA


def test_override_persona_without_language_falls_back() -> None:
    c = callee(language="en-IN")
    result = route(inputs(c=c, override=LookupRouting(agent="checkin", persona="meera")), catalog())
    assert result.decision.chosen.rank == 2
    assert result.language == "en-IN"
    assert result.persona_id == DEFAULT_PERSONA
    assert result.decision.chosen.persona_version_id == PERSONAS[DEFAULT_PERSONA].version_id
    assert "persona_language_fallback" in result.decision.warnings


def test_language_is_callee_language_when_allowed_else_agent_default() -> None:
    assert route(inputs(c=callee(language="en-IN")), catalog()).language == "en-IN"
    assert route(inputs(c=callee(language="ta-IN")), catalog()).language == "hi-IN"
    assert route(inputs(c=callee(language=None)), catalog()).language == "hi-IN"


def test_first_matching_enabled_rule_wins_and_trace_stops_there() -> None:
    miss = rule(PREMIUM)
    hit = rule(FOUND, agent_id=IN_ONLY, persona_id=BOTH_LANG_PERSONA)
    after = rule(FOUND)
    result = route(inputs(c=callee(attributes={"segment": "basic"})), catalog(miss, hit, after))
    assert (result.decision.chosen.rank, result.decision.chosen.source) == (3, "rule")
    assert (result.agent_id, result.persona_id) == (IN_ONLY, BOTH_LANG_PERSONA)
    assert [(t.rule_id, t.matched, t.first_failed_leaf) for t in result.decision.rules] == [
        (str(miss.id), False, 'callee.attributes.segment eq "premium"'),
        (str(hit.id), True, None),
    ]


def test_disabled_rules_are_not_traced() -> None:
    off = rule(FOUND, enabled=False)
    on = rule(FOUND, agent_id=IN_ONLY)
    result = route(inputs(), catalog(off, on))
    assert [t.rule_id for t in result.decision.rules] == [str(on.id)]
    assert result.agent_id == IN_ONLY


def test_rule_for_outbound_only_agent_is_skipped_inbound() -> None:
    skipped = rule(FOUND, agent_id=OUT_ONLY)
    result = route(inputs("inbound"), catalog(skipped))
    assert f"rule_agent_direction_mismatch:{skipped.id}" in result.decision.warnings
    assert result.decision.rules == []
    assert result.decision.chosen.rank == 5


def test_rule_for_unpublished_or_unknown_agent_is_skipped() -> None:
    draft = rule(FOUND, agent_id=DRAFT)
    gone = rule(FOUND, agent_id=uuid4())
    result = route(inputs(), catalog(draft, gone))
    assert f"rule_agent_unpublished:{draft.id}" in result.decision.warnings
    assert f"rule_agent_unpublished:{gone.id}" in result.decision.warnings
    assert result.decision.chosen.rank == 5


def test_web_direction_is_allowed_for_every_agent() -> None:
    result = route(inputs("web", override=LookupRouting(agent="collections")), catalog())
    assert (result.decision.chosen.rank, result.agent_id) == (2, OUT_ONLY)


def test_number_default_is_rank_4_inbound_only() -> None:
    inbound = route(inputs("inbound", number_default_agent_id=LINE), catalog())
    assert (inbound.decision.chosen.rank, inbound.decision.chosen.source, inbound.agent_id) == (
        4,
        "number_default",
        LINE,
    )
    outbound = route(inputs("outbound", number_default_agent_id=LINE), catalog())
    assert (outbound.decision.chosen.rank, outbound.agent_id) == (5, DEFAULT)
    draft = route(inputs("inbound", number_default_agent_id=DRAFT), catalog())
    assert draft.decision.chosen.rank == 5


def test_tenant_default_is_rank_5() -> None:
    result = route(inputs(), catalog())
    chosen = result.decision.chosen
    assert (chosen.rank, chosen.source) == (5, "tenant_default")
    assert (result.agent_id, result.persona_id) == (DEFAULT, DEFAULT_PERSONA)
    assert chosen.agent_version_id == AGENTS[DEFAULT].version_id
    assert result.decision.ruleset_version == 3
    assert result.rule_variables == {}


def test_unrunnable_tenant_default_raises() -> None:
    with pytest.raises(RoutingImpossible):
        route(inputs("outbound"), catalog(default=IN_ONLY))


def test_rule_variables_reach_the_result() -> None:
    result = route(inputs(), catalog(rule(FOUND, variables={"priority": "high", "tier": 2})))
    assert result.rule_variables == {"priority": "high", "tier": 2}


def test_local_hour_uses_callee_timezone_then_tenant() -> None:
    facts = facts_for(inputs(c=callee(timezone="Asia/Kolkata")), catalog(tz="America/New_York"))
    assert (facts["call.local_hour"], facts["call.local_time"], facts["call.weekday"]) == (9, "09:00", "sat")
    facts = facts_for(inputs(c=callee()), catalog(tz="America/New_York"))
    assert (facts["call.local_hour"], facts["call.local_time"], facts["call.weekday"]) == (23, "23:30", "fri")


def test_facts_cover_the_catalogue() -> None:
    history = ContactHistory(calls_count=4, last_called_at=NOW - timedelta(days=2, hours=5), last_outcome=None)
    lookup = LookupTrace(outcome="matched", http_status=200, latency_ms=12, attempt=1)
    c = callee(source="both", lookup_outcome="matched", attributes={"segment": "premium"})
    facts = facts_for(inputs("outbound", c=c, history=history, lookup=lookup, campaign="renewals"), catalog())
    assert facts == {
        "callee.found": True,
        "callee.source": "both",
        "callee.language": "hi-IN",
        "callee.attributes.segment": "premium",
        "lookup.outcome": "matched",
        "lookup.ambiguous": False,
        "call.direction": "outbound",
        "call.number": "+919000000010",
        "call.campaign": "renewals",
        "call.local_hour": 3,
        "call.local_time": "03:30",
        "call.weekday": "sat",
        "contact.calls_count": 4,
        "contact.days_since_last_call": 2,
    }


@pytest.mark.parametrize("due_on", [date(2026, 10, 20), datetime(2026, 10, 20, 8, 0, tzinfo=UTC), "2026-10-20"])
def test_date_attribute_is_an_iso_string_and_matches_a_date_leaf(due_on: object) -> None:
    c = callee(attributes={"due_on": due_on})
    assert facts_for(inputs(c=c), catalog())["callee.attributes.due_on"] == "2026-10-20"
    overdue = rule({"field": "callee.attributes.due_on", "op": "lt", "value": "2026-10-24"}, agent_id=IN_ONLY)
    result = route(inputs(c=c), catalog(overdue))
    assert (result.decision.chosen.rank, result.agent_id) == (3, IN_ONLY)
    assert result.decision.inputs_preview["callee.attributes.due_on"] == "2026-10-20"


def test_never_called_has_no_days_since_last_call() -> None:
    history = ContactHistory(calls_count=0, last_called_at=None, last_outcome=None)
    facts = facts_for(inputs(history=history), catalog())
    assert facts["contact.calls_count"] == 0
    assert "contact.days_since_last_call" not in facts


def test_placeholder_only_callee_is_not_found() -> None:
    c = CalleeContext(source="none", contact_id=uuid4(), phone="+919000000002")
    assert facts_for(inputs(c=c), catalog())["callee.found"] is False
    ambiguous = CalleeContext(source="none", ambiguous=True, candidates=[CalleeCandidate(contact_id=uuid4())])
    assert facts_for(inputs(c=ambiguous), catalog())["callee.found"] is True


def test_pii_attributes_never_reach_inputs_preview() -> None:
    c = callee(attributes={"segment": "premium", "dob": "1950-01-02", "aadhaar_last4": "1234"})
    result = route(inputs(c=c), catalog())
    preview = result.decision.inputs_preview
    assert preview["callee.attributes.segment"] == "premium"
    assert "callee.attributes.dob" not in preview
    assert "callee.attributes.aadhaar_last4" not in preview
    assert result.decision.inputs_digest == canonical_hash(facts_for(inputs(c=c), catalog()))
    assert result.decision.inputs_digest.startswith("sha256:")


def test_canonical_hash_ignores_key_order() -> None:
    assert canonical_hash({"a": 1, "b": [1, 2]}) == canonical_hash({"b": [1, 2], "a": 1})
    assert canonical_hash({"a": 1}) != canonical_hash({"a": 2})


def _ambiguous(primary: str, other: str) -> CalleeContext:
    ids = (uuid4(), uuid4())
    return CalleeContext(
        source="upload",
        ambiguous=True,
        contact_id=ids[0],
        phone="+919000000003",
        language="hi-IN",
        attributes={"segment": primary},
        candidates=[
            CalleeCandidate(contact_id=ids[0], language="hi-IN", attributes={"segment": primary}),
            CalleeCandidate(contact_id=ids[1], language="hi-IN", attributes={"segment": other}),
        ],
    )


def test_ambiguous_callee_routes_on_primary_and_records_candidate_routes() -> None:
    premium = rule(PREMIUM, agent_id=IN_ONLY)
    c = _ambiguous("premium", "basic")
    result = route(inputs(c=c), catalog(premium))
    assert (result.decision.chosen.rank, result.agent_id) == (3, IN_ONLY)
    assert [(r.contact_id, r.agent_version_id, r.rule_id) for r in result.decision.candidates] == [
        (c.candidates[0].contact_id, AGENTS[IN_ONLY].version_id, str(premium.id)),
        (c.candidates[1].contact_id, AGENTS[DEFAULT].version_id, None),
    ]
    assert route_candidates(inputs(c=c), catalog(premium), result) == result.decision.candidates


def test_unambiguous_callee_has_no_candidate_routes() -> None:
    result = route(inputs(), catalog(rule(FOUND)))
    assert result.decision.candidates == []
    assert route_candidates(inputs(), catalog(rule(FOUND)), result) == []


def test_override_choice_never_reports_identity_mismatch() -> None:
    premium = rule(PREMIUM, agent_id=IN_ONLY)
    c = _ambiguous("basic", "premium")
    extras: list[dict[str, Any]] = [{"override": LookupRouting(agent="checkin")}, {"explicit_agent_id": LINE}]
    for extra in extras:
        result = route(inputs(c=c, **extra), catalog(premium))
        assert result.decision.chosen.rank <= 2
        versions = {r.agent_version_id for r in result.decision.candidates}
        assert versions == {result.decision.chosen.agent_version_id}
        assert len(result.decision.candidates) == 2


# --- properties -----------------------------------------------------------------

POOL = [DEFAULT, CHECKIN, OUT_ONLY, IN_ONLY, DRAFT, LINE]
SLUGS = ["starter", "checkin", "collections", "helpdesk", "draft", "line", "nobody"]
PERSONA_POOL = [DEFAULT_PERSONA, HINDI_ONLY_PERSONA, BOTH_LANG_PERSONA, DRAFT_PERSONA]

leaves = st.sampled_from(
    [
        FOUND,
        PREMIUM,
        {"field": "call.direction", "op": "eq", "value": "inbound"},
        {"field": "call.local_hour", "op": "between", "value": [9, 17]},
        {"field": "contact.calls_count", "op": "gt", "value": 2},
        {"field": "callee.attributes.segment", "op": "missing"},
        {"field": "lookup.ambiguous", "op": "eq", "value": True},
    ]
)


@st.composite
def catalogs(draw: st.DrawFn) -> RoutingCatalog:
    agents: dict[UUID, AgentFacts] = {}
    for agent_id in POOL:
        if agent_id != DEFAULT and draw(st.booleans()):
            continue
        agent = AGENTS[agent_id]
        if agent_id != DEFAULT:
            directions = draw(st.sets(st.sampled_from(["inbound", "outbound"])))
            published = draw(st.booleans())
            agent = replace(agent, directions=frozenset(directions), version_id=uuid4() if published else None)
        agents[agent_id] = agent
    personas = {p: PERSONAS[p] for p in PERSONA_POOL if p == DEFAULT_PERSONA or draw(st.booleans())}
    rules = [
        rule(
            draw(st.one_of(leaves, st.builds(lambda xs: {"all": xs}, st.lists(leaves, min_size=1, max_size=3)))),
            agent_id=draw(st.sampled_from([*POOL, uuid4()])),
            persona_id=draw(st.none() | st.sampled_from(PERSONA_POOL)),
            enabled=draw(st.booleans()),
        )
        for _ in range(draw(st.integers(0, 4)))
    ]
    return RoutingCatalog(
        ruleset_version=draw(st.integers(1, 50)),
        rules=tuple(rules),
        agents=agents,
        personas=personas,
        tenant_default_agent_id=DEFAULT,
        attrs=ATTRS,
        tenant_timezone=draw(st.sampled_from(["UTC", "Asia/Kolkata", "America/New_York"])),
    )


@st.composite
def callees(draw: st.DrawFn) -> CalleeContext:
    odd = st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.binary(max_size=3),
        st.sets(st.integers(), max_size=2),
        st.just(object()),
        st.lists(st.floats(allow_nan=True, allow_infinity=True), max_size=3),
        st.dictionaries(st.text(max_size=3), st.floats(allow_nan=True, allow_infinity=True), max_size=2),
    )
    attrs = draw(
        st.dictionaries(
            st.sampled_from(["segment", "dob", "extra"]), st.sampled_from(["premium", "basic"]) | odd, max_size=3
        )
    )
    ambiguous = draw(st.booleans())
    candidates = (
        [CalleeCandidate(contact_id=uuid4(), attributes=draw(st.just(attrs) | st.just({}))) for _ in range(2)]
        if ambiguous
        else []
    )
    return CalleeContext(
        source=draw(st.sampled_from(["upload", "lookup", "both", "none"])),
        ambiguous=ambiguous,
        contact_id=uuid4(),
        phone="+919000000004",
        timezone=draw(st.none() | st.sampled_from(["Asia/Kolkata", "Europe/London"])),
        language=draw(st.none() | st.sampled_from(["hi-IN", "en-IN", "ta-IN"])),
        attributes=attrs,
        candidates=candidates,
    )


@st.composite
def route_inputs(draw: st.DrawFn) -> RouteInputs:
    slug = st.none() | st.sampled_from(SLUGS)
    override = draw(
        st.none() | st.builds(LookupRouting, agent=slug, persona=st.none() | st.sampled_from(["ravi", "meera", "x"]))
    )
    last = draw(st.none() | st.integers(0, 400).map(lambda d: NOW - timedelta(days=d)))
    history = draw(st.none() | st.just(ContactHistory(draw(st.integers(0, 9)), last, None)))
    return inputs(
        draw(st.sampled_from(["inbound", "outbound", "web"])),
        c=draw(callees()),
        now=NOW + timedelta(minutes=draw(st.integers(0, 60 * 24 * 7))),
        number_default_agent_id=draw(st.none() | st.sampled_from(POOL)),
        history=history,
        override=override,
        explicit_agent_id=draw(st.none() | st.sampled_from([*POOL, uuid4()])),
        explicit_persona_id=draw(st.none() | st.sampled_from(PERSONA_POOL)),
        explicit_agent_draft=draw(st.booleans()),
    )


def _runnable(agent: AgentFacts | None, direction: str) -> bool:
    return agent is not None and agent.version_id is not None and (direction == "web" or direction in agent.directions)


def _published(facts: AgentFacts | PersonaFacts | None) -> bool:
    return facts is not None and facts.version_id is not None


def _expected_rank(i: RouteInputs, cat: RoutingCatalog) -> int | None:
    """None = the request is refused."""
    if i.explicit_agent_id is not None:
        if i.explicit_agent_draft:
            if i.explicit_agent_id in cat.agents:
                return 1
        elif not _published(cat.agents.get(i.explicit_agent_id)):
            return None
        elif i.explicit_persona_id is not None and not _published(cat.personas.get(i.explicit_persona_id)):
            return None
        else:
            return 1
    if i.override is not None and i.override.agent is not None:
        by_slug = {a.slug: a for a in cat.agents.values()}
        if _runnable(by_slug.get(i.override.agent), i.direction):
            return 2
    facts = facts_for(i, cat)
    for r in cat.rules:
        if r.enabled and _runnable(cat.agents.get(r.agent_id), i.direction) and evaluate(r.conditions, facts).matched:
            return 3
    if i.direction == "inbound" and i.number_default_agent_id is not None:
        if _runnable(cat.agents.get(i.number_default_agent_id), "inbound"):
            return 4
    return 5


@settings(max_examples=300, deadline=None)
@given(inputs=route_inputs(), catalog=catalogs())
def test_tenant_default_is_always_reachable_and_route_never_raises(
    inputs: RouteInputs, catalog: RoutingCatalog
) -> None:
    if _expected_rank(inputs, catalog) is None:
        with pytest.raises(RequestRefused):
            route(inputs, catalog)
        return
    result = route(inputs, catalog)
    assert result.agent_id in catalog.agents
    assert result.language in catalog.agents[result.agent_id].languages
    assert result.decision.chosen.language == result.language
    assert result.decision.inputs_digest.startswith("sha256:")
    assert not any(
        k.startswith("callee.attributes.") and k not in ("callee.attributes.segment", "callee.attributes.due_on")
        for k in result.decision.inputs_preview
    )
    if inputs.callee.ambiguous:
        assert len(result.decision.candidates) == len(inputs.callee.candidates)


@settings(max_examples=300, deadline=None)
@given(inputs=route_inputs(), catalog=catalogs())
def test_precedence_holds(inputs: RouteInputs, catalog: RoutingCatalog) -> None:
    expected = _expected_rank(inputs, catalog)
    if expected is None:
        with pytest.raises(RequestRefused):
            route(inputs, catalog)
    else:
        assert route(inputs, catalog).decision.chosen.rank == expected
