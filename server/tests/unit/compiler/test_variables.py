from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from kahiye.compiler import build_namespace, out_of_scope, system_vars, timezone_for, vars_layer
from kahiye.contracts import AgentConfig, CalleeContext, TurnProfileRef
from kahiye.contracts.agent import VariableDef
from kahiye.tenants.starter import starter_agent

AGENT = starter_agent(persona_id=UUID(int=1), locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1))
BASE = {
    "agent": {"name": "Starter agent", "purpose_statement": ""},
    "tenant": {"brand": "Demo", "constants": {}},
    "persona": {"name": "Sahayak", "tone": ""},
    "system": {"locale": "hi-IN"},
    "callee": {"first_name": "Asha", "honorific": "ji"},
}
CALLEE = CalleeContext(
    source="lookup",
    lookup_outcome="matched",
    contact_id=UUID(int=7),
    external_id="crm-7",
    name="Asha Verma",
    first_name="Asha",
    language="hi-IN",
    attributes={"plan": "plus"},
    variables={"plan": "plus", "visits": 4},
)


def agent_with_variables(*variables: VariableDef) -> AgentConfig:
    return AGENT.model_copy(update={"variables": list(variables)})


def test_vars_precedence_agent_default_then_lookup_then_request():
    agent = agent_with_variables(
        VariableDef(key="plan", type="string", default="basic"),
        VariableDef(key="visits", type="number", default=1),
        VariableDef(key="vip", type="boolean", default=False),
        VariableDef(key="note", type="string"),
    )
    assert vars_layer(agent, CalleeContext(), {}) == {"plan": "basic", "visits": 1, "vip": False}
    assert vars_layer(agent, CALLEE, {}) == {"plan": "plus", "visits": 4, "vip": False}
    assert vars_layer(agent, CALLEE, {"visits": 9, "extra": "x"}) == {
        "plan": "plus",
        "visits": 9,
        "vip": False,
        "extra": "x",
    }


def test_reserved_request_keys_never_enter_vars():
    layer = vars_layer(AGENT, CALLEE, {"_faults": "x", "_turn_profile_override": "y", "plan": "max"})
    assert layer == {"plan": "max", "visits": 4}


def test_reserved_namespaces_cannot_be_overridden():
    vars_ = vars_layer(AGENT, CALLEE, {"tenant": "evil", "system": "evil", "persona": "evil"})
    namespace = build_namespace(BASE, callee=CALLEE, vars_=vars_)
    assert {root: namespace[root] for root in ("agent", "tenant", "persona", "system", "callee")} == BASE
    assert (namespace["vars"]["tenant"], namespace["vars"]["system"], namespace["vars"]["persona"]) == ("evil",) * 3


def test_pre_identity_namespace_holds_only_the_reserved_roots_and_the_greeting_fields():
    namespace = build_namespace(BASE | {"contact": {"name": "leak"}}, callee=None, vars_={"plan": "plus"})
    assert namespace == BASE


def test_callee_namespace_adds_contact_lookup_and_vars():
    namespace = build_namespace(BASE, callee=CALLEE, vars_={"plan": "plus"})
    assert namespace == BASE | {
        "contact": {
            "name": "Asha Verma",
            "external_id": "crm-7",
            "language": "hi-IN",
            "attributes": {"plan": "plus"},
        },
        "lookup": {"outcome": "matched", "ambiguous": False},
        "vars": {"plan": "plus"},
        "memory": {},
        "trends": {},
        "campaign": {},
    }


@pytest.mark.parametrize(
    "path, pre_identity, callee",
    [
        ("contact.name", False, True),
        ("vars.x", False, True),
        ("lookup.outcome", False, True),
        ("memory.digest", False, True),
        ("trends.mood.last", False, True),
        ("campaign.name", False, True),
        ("callee.attributes", False, False),
        ("unknown.x", False, False),
        ("callee.first_name", True, True),
        ("callee.honorific", True, True),
        ("system.weekday", True, True),
        ("tenant.constants.helpline", True, True),
    ],
)
def test_out_of_scope_paths_are_found(path, pre_identity, callee):
    assert out_of_scope([path], "pre_identity") == ([] if pre_identity else [path])
    assert out_of_scope([path], "callee") == ([] if callee else [path])


def test_system_vars_use_the_callee_timezone_then_the_tenant_timezone():
    now = datetime(2026, 10, 4, 20, 45, tzinfo=UTC)
    assert timezone_for(CalleeContext(timezone="America/New_York"), "Asia/Kolkata") == ZoneInfo("America/New_York")
    assert timezone_for(CalleeContext(), "Asia/Kolkata") == ZoneInfo("Asia/Kolkata")
    assert system_vars(now, timezone_for(CalleeContext(), "Asia/Kolkata"), "outbound", "hi-IN") == {
        "now": "2026-10-05 02:15",
        "date": "2026-10-05",
        "weekday": "Monday",
        "call_direction": "outbound",
        "locale": "hi-IN",
    }
    callee_tz = timezone_for(CalleeContext(timezone="America/New_York"), "Asia/Kolkata")
    assert system_vars(now, callee_tz, "inbound", "en-IN")["now"] == "2026-10-04 16:45"
    assert system_vars(now, callee_tz, "inbound", "en-IN")["weekday"] == "Sunday"
