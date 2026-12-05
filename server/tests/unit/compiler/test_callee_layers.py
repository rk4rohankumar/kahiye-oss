from dataclasses import replace
from uuid import UUID

from compile_fixtures import compile_inputs

from kahiye.compiler import compile_call, compile_plan
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.contracts.callsetup import CalleeCandidate

CONTEXT = (
    "Plan {{ contact.attributes.plan }}; diagnosis {{ contact.attributes.diagnosis }};"
    " tier {{ contact.attributes.tier }}; hidden {{ contact.attributes.internal }}; priority {{ vars.priority }}."
)
KNOWN = CalleeContext(
    source="upload",
    lookup_outcome="unmatched",
    contact_id=UUID(int=1),
    name="Asha Verma",
    first_name="Asha",
    attributes={"plan": "VISIBLE_PLAN", "diagnosis": "SENSITIVE_DX", "tier": "UNDECLARED_TIER", "internal": "HIDDEN_X"},
    variables={"priority": "medium"},
)
VISIBLE = frozenset({"plan", "diagnosis", "tier"})


def agent(**fields) -> AgentConfig:
    payload = compile_inputs().agent.model_dump(mode="json") | {
        "post_identity_context": CONTEXT,
        "identity": {"check": "none"},
        "variables": [{"key": "priority", "type": "string", "default": "none"}],
    }
    return AgentConfig.model_validate(payload | fields)


def compile_known(**overrides) -> CompiledCall:
    return compile_call(compile_inputs(agent=agent(), callee=KNOWN, visible_attributes=VISIBLE, **overrides))


def every_text(compiled: CompiledCall) -> str:
    return compiled.flow.role_message + "".join(node.model_dump_json() for node in compiled.flow.nodes.values())


def test_sensitive_and_prompt_visible_attributes_reach_post_identity_context():
    text = every_text(compile_known())
    assert "Plan VISIBLE_PLAN; diagnosis SENSITIVE_DX; tier UNDECLARED_TIER; hidden ;" in text


def test_hidden_attribute_never_reaches_any_node():
    compiled = compile_known()
    assert "HIDDEN_X" not in every_text(compiled)
    assert "HIDDEN_X" not in compiled.model_dump_json()
    ambiguous = CalleeContext(
        source="upload",
        ambiguous=True,
        candidates=[
            CalleeCandidate(contact_id=UUID(int=1), name="Asha", attributes={"internal": "HIDDEN_X", "plan": "P1"}),
            CalleeCandidate(contact_id=UUID(int=2), name="Ravi", attributes={"internal": "HIDDEN_X", "plan": "P2"}),
        ],
    )
    plan = compile_call(compile_inputs(agent=agent(), callee=ambiguous, visible_attributes=VISIBLE))
    assert "HIDDEN_X" not in every_text(plan) and "P1" in every_text(plan)
    unfiltered = compile_call(compile_inputs(agent=agent(), callee=KNOWN))
    assert "HIDDEN_X" in every_text(unfiltered)


def test_rule_variables_override_request_variables():
    compiled = compile_known(request_variables={"priority": "low"}, rule_variables={"priority": "high"})
    assert "priority high." in every_text(compiled)
    assert "priority low." in every_text(compile_known(request_variables={"priority": "low"}))


def test_compiled_call_lists_candidate_ids_and_ruleset_version():
    ambiguous = CalleeContext(
        source="lookup",
        lookup_outcome="ambiguous",
        ambiguous=True,
        candidates=[
            CalleeCandidate(contact_id=UUID(int=2), name="Ravi"),
            CalleeCandidate(contact_id=None, name="Meera"),
            CalleeCandidate(contact_id=UUID(int=3), name="Kiran"),
        ],
    )
    result = compile_plan(compile_inputs(callee=ambiguous, ruleset_version=7))
    assert result.compiled.call.candidates == [UUID(int=2), UUID(int=3)]
    assert (result.compiled.call.contact_id, result.compiled.versions.ruleset_version) == (None, 7)
    known = compile_call(compile_inputs(callee=KNOWN))
    assert (known.call.contact_id, known.call.candidates, known.versions.ruleset_version) == (UUID(int=1), [], None)


def test_ambiguous_greeting_names_nobody_before_identity():
    base = compile_inputs()
    persona = base.persona.model_copy(update={"greeting_style": {"hi-IN": "Namaste {{ callee.first_name }}."}})
    candidates = [
        CalleeCandidate(contact_id=UUID(int=2), name="Ravi Kumar", first_name="Ravi"),
        CalleeCandidate(contact_id=UUID(int=3), name="Meera Shah", first_name="Meera"),
    ]
    filled = CalleeContext(source="upload", ambiguous=True, candidates=candidates, name="Ravi Kumar", first_name="Ravi")
    compiled = compile_call(replace(base, persona=persona, callee=filled))
    assert compiled.fixed_texts["hi-IN"]["greeting"].text == "Namaste ."
    known = compile_call(replace(base, persona=persona, callee=KNOWN))
    assert known.fixed_texts["hi-IN"]["greeting"].text == "Namaste Asha."
