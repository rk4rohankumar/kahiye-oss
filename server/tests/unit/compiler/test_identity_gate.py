from uuid import UUID

import pytest
from compile_fixtures import compile_inputs, flow_agent

from kahiye.compiler import CALL_CONNECTED, compile_call, known, platform_note_text
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.contracts.callsetup import CalleeCandidate

CONTEXT = "The caller is {{ contact.name }} on plan {{ contact.attributes.plan }} ({{ lookup.outcome }})."
ASHA = CalleeCandidate(contact_id=UUID(int=1), name="Asha Verma", first_name="Asha", attributes={"plan": "SENTINEL_1"})
RAVI = CalleeCandidate(contact_id=UUID(int=2), name="Ravi Kumar", attributes={"plan": "SENTINEL_2"})
MEERA = CalleeCandidate(contact_id=UUID(int=3), name="Meera Shah", attributes={"plan": "SENTINEL_3"})
KNOWN = CalleeContext(
    source="lookup",
    lookup_outcome="matched",
    contact_id=UUID(int=1),
    name="Asha Verma",
    first_name="Asha",
    attributes={"plan": "SENTINEL_1"},
)


def ambiguous(*candidates: CalleeCandidate) -> CalleeContext:
    return CalleeContext(source="lookup", lookup_outcome="ambiguous", ambiguous=True, candidates=list(candidates))


def agent(**fields) -> AgentConfig:
    payload = compile_inputs().agent.model_dump(mode="json") | {
        "post_identity_context": CONTEXT,
        "memory": {"read": True},
    }
    return AgentConfig.model_validate(payload | fields)


def compile_with(config: AgentConfig, callee: CalleeContext) -> CompiledCall:
    return compile_call(compile_inputs(agent=config, callee=callee))


def compiled(callee: CalleeContext, **fields) -> CompiledCall:
    return compile_with(agent(**fields), callee)


def text(node) -> str:
    return "\n".join(message.content for message in node.task_messages) + node.model_dump_json(include={"functions"})


def names(node) -> list[str]:
    return [function.name for function in node.functions]


def test_known_means_a_contact_from_a_real_source():
    assert known(KNOWN) is True
    assert known(CalleeContext()) is False
    assert known(KNOWN.model_copy(update={"source": "none"})) is False
    assert known(KNOWN.model_copy(update={"contact_id": None})) is False


def test_known_callee_with_name_confirm_gets_verify_identity_first():
    plan = compiled(KNOWN)
    assert (plan.flow.initial_node, list(plan.flow.nodes)) == ("verify_identity", ["verify_identity", "main"])
    verify, main = plan.flow.nodes["verify_identity"], plan.flow.nodes["main"]
    task = (
        "Before anything else, ask politely whether you are speaking with Asha, using the honorific ji."
        " Share nothing about them until they confirm. Call identity_confirmed when they confirm, identity_denied"
        " when they say no, and wrong_number when they say this is the wrong number."
    )
    assert verify.task_messages[0].content == f"{platform_note_text('node', task)}\n\n{CALL_CONNECTED}"
    assert verify.task_messages[1].role == "assistant" and verify.pre_identity is True
    assert names(verify) == [
        "identity_confirmed",
        "identity_denied",
        "wrong_number",
        "end_call",
        "opt_out",
        "decline_recording",
    ]
    confirmed = verify.functions[0]
    assert (confirmed.properties, confirmed.transition_to) == ({}, "main")
    assert (verify.functions[1].transition_to, verify.functions[2].transition_to) == (None, None)
    note = platform_note_text("callee_context", "The caller is Asha Verma on plan SENTINEL_1 (matched).")
    assert main.task_messages[0].content == note and len(main.task_messages) == 1
    assert main.pre_identity is False
    assert "SENTINEL" not in text(verify) + plan.flow.role_message
    assert [tool.name for tool in plan.tools] == ["end_call", "opt_out", "decline_recording"]


def test_check_none_and_known_callee_puts_context_in_the_entry_seed():
    plan = compiled(KNOWN, identity={"check": "none"})
    assert list(plan.flow.nodes) == ["main"]
    note = platform_note_text("callee_context", "The caller is Asha Verma on plan SENTINEL_1 (matched).")
    assert plan.flow.nodes["main"].task_messages[0].content == f"{note}\n\n{CALL_CONNECTED}"
    assert plan.flow.nodes["main"].pre_identity is True


@pytest.mark.parametrize(
    "callee",
    [CalleeContext(), KNOWN.model_copy(update={"source": "none"}), KNOWN.model_copy(update={"contact_id": None})],
    ids=["unknown", "placeholder", "no-contact"],
)
def test_unknown_caller_gets_no_callee_context(callee):
    for identity in ({}, {"check": "none"}):
        plan = compiled(callee, identity=identity)
        assert list(plan.flow.nodes) == ["main"]
        assert plan.flow.nodes["main"].task_messages[0].content == CALL_CONNECTED
        assert "SENTINEL" not in plan.model_dump_json() and "callee_context" not in plan.model_dump_json()


@pytest.mark.parametrize("candidates", [(ASHA, RAVI), (ASHA, RAVI, MEERA)], ids=["two", "three"])
def test_ambiguous_callee_gets_one_node_per_candidate_with_only_its_data(candidates):
    plan = compiled(ambiguous(*candidates), identity={"check": "none"})
    count = len(candidates)
    mains = [f"main_{n}" for n in range(1, count + 1)]
    assert list(plan.flow.nodes) == ["verify_identity", *mains]
    verify = plan.flow.nodes["verify_identity"]
    confirmed = verify.functions[0]
    assert confirmed.transition_to is None and confirmed.required == ["candidate"]
    assert confirmed.properties["candidate"]["enum"] == [str(n) for n in range(1, count + 1)]
    first_names = " or ".join(["Asha", "Ravi", "Meera"][:count])
    assert f"speaking with {first_names}, using the honorific ji." in verify.task_messages[0].content
    assert "SENTINEL" not in text(verify) and "Verma" not in text(verify) and "Kumar" not in text(verify)
    for n, name in enumerate(mains, 1):
        node = plan.flow.nodes[name]
        assert node.pre_identity is False
        assert f"SENTINEL_{n}" in text(node)
        assert [s for s in ("SENTINEL_1", "SENTINEL_2", "SENTINEL_3") if s in text(node)] == [f"SENTINEL_{n}"]


@pytest.mark.parametrize("on_denied, target", [("take_message", "take_message"), ("end_call", None)])
def test_identity_denied_routes_per_on_denied(on_denied, target):
    plan = compiled(KNOWN, identity={"on_denied": on_denied})
    denied = plan.flow.nodes["verify_identity"].functions[1]
    assert (denied.name, denied.transition_to) == ("identity_denied", target)
    assert ("take_message" in plan.flow.nodes) is (target is not None)
    if target:
        assert plan.flow.nodes["take_message"].pre_identity is True
        assert "SENTINEL" not in text(plan.flow.nodes["take_message"])


def test_flow_steps_are_copied_per_candidate_with_suffixed_transitions():
    config = flow_agent(post_identity_context=CONTEXT, memory={"read": True})
    plan = compile_with(config, ambiguous(ASHA, RAVI))
    copies = [f"{step}__c{n}" for n in (1, 2) for step in ("intake", "details", "wrap")]
    assert list(plan.flow.nodes) == ["verify_identity", *copies, "take_message"]
    intake = plan.flow.nodes["intake__c2"]
    go = {function.name: function.transition_to for function in intake.functions if function.name.startswith("go_")}
    assert go == {"go_reason_known": "details__c2", "go_leave_message": "take_message"}
    assert plan.flow.nodes["details__c2"].functions[3].transition_to == "wrap__c2"
    context = platform_note_text("callee_context", "The caller is Ravi Kumar on plan SENTINEL_2 (ambiguous).")
    step = platform_note_text("node", "Ask why the caller is calling Demo today.")
    assert intake.task_messages[0].content == f"{context}\n\n{step}" and len(intake.task_messages) == 1
    assert [name for name, node in plan.flow.nodes.items() if node.pre_identity] == ["verify_identity", "take_message"]
    single = compile_with(config, KNOWN)
    assert list(single.flow.nodes) == ["verify_identity", "intake", "details", "wrap", "take_message"]
    assert single.flow.nodes["verify_identity"].functions[0].transition_to == "intake"
