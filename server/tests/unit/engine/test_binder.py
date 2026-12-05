from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from call_driver import Driven, clip, drive
from compile_fixtures import bilingual_inputs, compile_inputs, flow_agent
from pipecat.flows import NO_RESPONSE, ContextStrategy, FlowsFunctionSchema
from pipecat.frames.frames import (
    Frame,
    LLMMessagesAppendFrame,
    LLMMessagesUpdateFrame,
    LLMSummarizeContextFrame,
    LLMUpdateSettingsFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call, load_platform_texts
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.contracts.callsetup import CalleeCandidate
from kahiye.engine.binder import (
    FAREWELL_NODE,
    BasicTools,
    escape_braces,
    expected_context_initial,
    farewell_node,
    flow_nodes,
    platform_note,
)
from kahiye.engine.fakes import FakeScript, FakeTurn

pytestmark = PIPECAT_STRICT
COMPILED = compile_call(compile_inputs())
FLOW = compile_call(compile_inputs(agent=flow_agent()))
ASHA = CalleeCandidate(contact_id=UUID(int=1), name="Asha Verma", first_name="Asha")
RAVI = CalleeCandidate(contact_id=UUID(int=2), name="Ravi Kumar", first_name="Ravi")


def gate_plan(callee: CalleeContext, **fields: Any) -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {"memory": {"read": True}}
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(agent | fields), callee=callee))


KNOWN = CalleeContext(source="lookup", lookup_outcome="matched", contact_id=UUID(int=1), name="Asha Verma")
AMBIGUOUS = CalleeContext(source="lookup", lookup_outcome="ambiguous", ambiguous=True, candidates=[ASHA, RAVI])
PLANS = {
    "simple": COMPILED,
    "flow": FLOW,
    "bilingual": compile_call(bilingual_inputs(tools={"builtins": {"switch_language": True}})),
    "escalation": compile_call(
        compile_inputs(
            agent=flow_agent(
                escalation={"enabled": True},
                transfer={"targets": [{"label": "Urgent", "e164": "+919000000004", "hours": "24x7", "urgent": True}]},
            )
        )
    ),
    "gate": gate_plan(KNOWN, identity={"on_denied": "take_message"}),
    "candidates": gate_plan(AMBIGUOUS),
}


class Tools(BasicTools):
    def __init__(self, compiled: CompiledCall = COMPILED):
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.ends: list[str] = []
        super().__init__(compiled, lambda kind, payload: self.events.append((kind, payload)), self.ends.append)


def flow_manager(**state: Any) -> Any:
    queued: list[Frame] = []

    async def queue_frame(frame: Frame) -> None:
        queued.append(frame)

    return SimpleNamespace(state=state, worker=SimpleNamespace(queue_frame=queue_frame), queued=queued)


def function(node: Any, name: str) -> Any:
    return next(f for f in node["functions"] if isinstance(f, FlowsFunctionSchema) and f.name == name)


def with_role_message(compiled: CompiledCall, role_message: str) -> CompiledCall:
    return compiled.model_copy(update={"flow": compiled.flow.model_copy(update={"role_message": role_message})})


class Pushes(BaseObserver):
    def __init__(self) -> None:
        super().__init__()
        self.frames: list[Frame] = []

    async def on_push_frame(self, data: FramePushed):
        if data.frame not in self.frames:
            self.frames.append(data.frame)


async def one_turn(driven: Driven) -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip("haan_bataiye"))
    await driven.media.send_silence(1.5)
    await driven.media.disconnect()


async def until_closed(driven: Driven) -> None:
    while not driven.media.closed.is_set():
        await driven.media.send_silence(0.2)


def test_binder_passes_role_message_and_task_messages_verbatim():
    node: Any = flow_nodes(COMPILED, Tools())["main"]
    main = COMPILED.flow.nodes["main"]
    assert (node["name"], node.get("role_message"), node.get("respond_immediately")) == (
        "main",
        COMPILED.flow.role_message,
        False,
    )
    assert node["task_messages"] == [message.model_dump() for message in main.task_messages]
    for function, spec in zip(node.get("functions", []), main.functions, strict=True):
        assert isinstance(function, FlowsFunctionSchema)
        assert (function.name, function.description, function.properties, function.required) == (
            spec.name,
            spec.description,
            spec.properties,
            spec.required,
        )
        assert function.cancel_on_interruption is True


@pytest.mark.parametrize("plan", PLANS.values(), ids=PLANS.keys())
def test_every_compiled_function_has_a_handler(plan):
    nodes = flow_nodes(plan, Tools(plan))
    assert list(nodes) == list(plan.flow.nodes)
    for name, node in plan.flow.nodes.items():
        bound = [
            function.name for function in nodes[name].get("functions", []) if isinstance(function, FlowsFunctionSchema)
        ]
        assert bound == [function.name for function in node.functions]
    entry = nodes[plan.flow.initial_node]
    assert entry.get("respond_immediately") is False and entry.get("role_message") == plan.flow.role_message
    assert all(node.get("respond_immediately") is True for name, node in nodes.items() if node is not entry)


def test_unknown_function_raises():
    main = COMPILED.flow.nodes["main"]
    spec = main.functions[0]
    extra = main.model_copy(update={"functions": [spec, spec.model_copy(update={"name": "transfer"})]})
    compiled = COMPILED.model_copy(update={"flow": COMPILED.flow.model_copy(update={"nodes": {"main": extra}})})
    with pytest.raises(ValueError, match=r"no handler for functions \['transfer'\]"):
        flow_nodes(compiled, Tools(compiled))


async def test_go_exit_refuses_missing_fields_then_transitions():
    nodes = flow_nodes(FLOW, Tools(FLOW))
    go = function(nodes["intake"], "go_reason_known")
    assert await go.handler({}, flow_manager()) == {"status": "missing", "missing": ["reason"]}
    assert await go.handler({}, flow_manager(fields={"reason": "billing"})) == ({"status": "ok"}, nodes["details"])
    leave = function(nodes["intake"], "go_leave_message")
    assert await leave.handler({}, flow_manager()) == ({"status": "ok"}, nodes["take_message"])


async def test_save_answers_validates_and_reports_missing_required():
    fields = [
        {
            "key": "reason",
            "type": "enum",
            "enum_values": ["billing", "support"],
            "required": True,
            "collect_in_call": True,
        },
        {"key": "callback_day", "type": "date", "collect_in_call": True},
    ]
    flow = flow_agent().flow
    assert flow is not None
    intake = flow.nodes["intake"].model_copy(update={"fields": ["reason", "callback_day"]})
    agent = flow_agent(fields=fields, flow=flow.model_copy(update={"nodes": flow.nodes | {"intake": intake}}))
    plan = compile_call(compile_inputs(agent=agent))
    tools = Tools(plan)
    save = function(flow_nodes(plan, tools)["intake"], "save_answers")
    manager = flow_manager()
    assert await save.handler({"callback_day": "2026-10-12"}, manager) == {
        "saved": ["callback_day"],
        "missing_required": ["reason"],
    }
    invalid = await save.handler({"reason": "refund", "callback_day": "soon"}, manager)
    assert invalid["status"] == "invalid" and [e["field"] for e in invalid["errors"]] == ["reason", "callback_day"]
    assert await save.handler({"reason": "billing"}, manager) == {"saved": ["reason"], "missing_required": []}
    assert manager.state["fields"] == {"callback_day": "2026-10-12", "reason": "billing"}
    assert [payload for kind, payload in tools.events if kind == "answers_saved"] == [
        {"node": "intake", "keys": ["callback_day"], "missing_required": ["reason"]},
        {"node": "intake", "keys": ["reason"], "missing_required": []},
    ]


async def test_summarize_node_appends_with_a_summary_pre_action_never_reset_with_summary():
    nodes: dict[str, Any] = flow_nodes(FLOW, Tools(FLOW))
    for name, node in nodes.items():
        assert node.get("context_strategy").strategy is ContextStrategy.APPEND
        types = [action["type"] for action in node.get("pre_actions", [])]
        assert types == [f"node_enter:{name}", *(["summarize"] if name == "wrap" else [])]
    summarize = nodes["wrap"].get("pre_actions", [])[1]
    manager = flow_manager()
    await summarize["handler"](summarize, manager)
    [frame] = manager.queued
    assert isinstance(frame, LLMSummarizeContextFrame) and frame.config is not None
    assert (
        frame.config.summarization_prompt,
        frame.config.min_messages_after_summary,
        frame.config.target_context_tokens,
    ) == (load_platform_texts().summary_prompt, 4, 400)


async def test_identity_functions_transition_or_end():
    tools = Tools(PLANS["gate"])
    nodes = flow_nodes(PLANS["gate"], tools)
    verify, manager = nodes["verify_identity"], flow_manager()
    assert await function(verify, "identity_confirmed").handler({}, manager) == ({"status": "ok"}, nodes["main"])
    assert await function(verify, "identity_denied").handler({}, manager) == ({"status": "ok"}, nodes["take_message"])
    result = await function(nodes["take_message"], "end_call").handler({"reason": "goals_met"}, manager)
    assert result == ({"status": "ending"}, farewell_node(PLANS["gate"].fixed_texts["hi-IN"]["farewell"].text))
    assert tools.ends == ["identity_denied"]
    candidates = flow_nodes(PLANS["candidates"], Tools(PLANS["candidates"]))
    confirmed = function(candidates["verify_identity"], "identity_confirmed")
    assert await confirmed.handler({"candidate": "2"}, flow_manager()) == ({"status": "ok"}, candidates["main_2"])


@pytest.mark.parametrize("candidate", ["0", "3", "-1", "two"])
async def test_identity_confirmed_rejects_a_candidate_outside_the_list(candidate):
    candidates = flow_nodes(PLANS["candidates"], Tools(PLANS["candidates"]))
    confirmed = function(candidates["verify_identity"], "identity_confirmed")
    assert await confirmed.handler({"candidate": candidate}, flow_manager()) == {"status": "invalid"}


async def test_identity_confirmed_moves_to_the_chosen_candidates_first_step():
    flow = flow_agent().flow
    assert flow is not None
    reordered = flow.model_copy(update={"nodes": {"details": flow.nodes["details"]} | dict(flow.nodes)})
    plan = compile_call(compile_inputs(agent=flow_agent(flow=reordered.model_dump()), callee=AMBIGUOUS))
    nodes = flow_nodes(plan, Tools(plan))
    confirmed = function(nodes["verify_identity"], "identity_confirmed")
    assert await confirmed.handler({"candidate": "2"}, flow_manager()) == ({"status": "ok"}, nodes["intake__c2"])


def test_platform_note_is_one_user_text_block():
    assert platform_note("wrap_up", "Finish now.") == {
        "role": "user",
        "content": [{"type": "text", "text": '<platform_note kind="wrap_up">Finish now.</platform_note>'}],
    }


async def test_platform_note_is_one_user_text_block_and_an_event():
    async def note(driven: Driven) -> None:
        await driven.handle.note("wrap_up", "Finish now.")

    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")])
    driven = await drive(COMPILED, script, one_turn, on_connected=note)
    [request] = script.requests
    assert platform_note("wrap_up", "Finish now.") in request.messages
    assert [event.payload for event in driven.record.events if event.type == "platform_note"] == [
        {"kind": "wrap_up", "text": "Finish now."}
    ]


async def test_binder_sends_the_role_message_unchanged_to_the_llm():
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")])
    await drive(COMPILED, script, one_turn)
    [request] = script.requests
    assert request.system == COMPILED.flow.role_message
    assert request.messages[:2] == [message.model_dump() for message in COMPILED.flow.nodes["main"].task_messages]
    assert request.tools == ["end_call", "opt_out", "decline_recording"]


async def test_binder_escapes_braces_so_flows_keeps_them_literal():
    assert escape_braces("{{ persona.name }} and {{x}}") == "\\{{ persona.name }} and \\{{x}}"
    compiled = with_role_message(COMPILED, "Say {{ persona.name }} literally.")
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")])
    await drive(compiled, script, one_turn)
    assert script.requests[0].system == "Say {{ persona.name }} literally."


@pytest.mark.parametrize("plan", [COMPILED, FLOW], ids=["simple", "flow"])
async def test_llm_context_initial_equals_what_the_plan_implies(plan):
    script = FakeScript(transcripts=["haan bataiye"], replies=[FakeTurn("ji.")])
    driven = await drive(plan, script, one_turn)
    [event] = [event.payload for event in driven.record.events if event.type == "llm.context_initial"]
    expected = expected_context_initial(plan)
    assert event == expected | {"messages": [*expected["messages"], {"role": "user", "content": "haan bataiye"}]}
    [request] = script.requests
    assert (request.system, request.messages) == (event["system"], event["messages"])
    assert request.tools == [tool["name"] for tool in event["tools"]]


async def test_tool_results_are_fed_back_into_the_context():
    script = FakeScript(
        transcripts=["billing ke baare mein"],
        replies=[FakeTurn(tool=("save_answers", {"reason": "billing"})), FakeTurn("theek hai.")],
    )
    driven = await drive(FLOW, script, one_turn)
    assert len(script.requests) == 2
    [result] = [message for message in script.requests[1].messages if message["role"] == "tool"]
    assert result["content"] == '{"saved": ["reason"], "missing_required": []}'
    assert [event.payload for event in driven.record.events if event.type == "answers_saved"] == [
        {"node": "intake", "keys": ["reason"], "missing_required": []}
    ]


async def test_end_call_records_the_steps_unsaved_fields_and_still_ends():
    tools = Tools(FLOW)
    end_call = function(flow_nodes(FLOW, tools)["details"], "end_call")
    result = await end_call.handler({"reason": "goals_met"}, flow_manager(fields={"reason": "billing"}))
    assert result[0] == {"status": "ending"} and tools.ends == ["goals_met"]
    missing = {"node": "details", "missing": ["callback_day"], "missing_required": []}
    assert [payload for kind, payload in tools.events if kind == "fields_missing"] == [missing]
    saved = Tools(FLOW)
    end_saved = function(flow_nodes(FLOW, saved)["details"], "end_call")
    await end_saved.handler({"reason": "goals_met"}, flow_manager(fields={"callback_day": "2026-10-22"}))
    assert [kind for kind, _ in saved.events if kind == "fields_missing"] == []
    wrap = Tools(FLOW)
    await function(flow_nodes(FLOW, wrap)["wrap"], "end_call").handler({"reason": "goals_met"}, flow_manager())
    assert [kind for kind, _ in wrap.events if kind == "fields_missing"] == []


async def test_end_call_is_idempotent():
    tools = Tools()
    end_call = function(flow_nodes(COMPILED, tools)["main"], "end_call")
    manager = flow_manager()
    first = await end_call.handler({"reason": "goals_met"}, manager)
    again = await end_call.handler({"reason": "other"}, manager)
    assert (first, again, tools.ends) == (
        ({"status": "ending"}, farewell_node(COMPILED.fixed_texts["hi-IN"]["farewell"].text)),
        ({"status": "already_ending"}, NO_RESPONSE),
        ["goals_met"],
    )
    assert farewell_node("Goodbye!") == {
        "name": FAREWELL_NODE,
        "task_messages": [],
        "respond_immediately": False,
        "pre_actions": [{"type": "end_conversation", "text": "Goodbye!", "append_text_to_context": False}],
    }


async def test_end_call_speaks_the_farewell_then_ends():
    script = FakeScript(transcripts=["theek hai"], replies=[FakeTurn(tool=("end_call", {"reason": "goals_met"}))])

    async def caller(driven: Driven) -> None:
        await driven.media.send_silence(0.3)
        await driven.media.send_audio(clip("theek_hai"))
        await until_closed(driven)

    driven = await drive(COMPILED, script, caller)
    farewell = COMPILED.fixed_texts["hi-IN"]["farewell"].text
    assert driven.ends == ["goals_met"]
    assert [(t.role, t.source, t.spoken_text) for t in driven.record.turns][-1] == ("assistant", "system", farewell)
    assert driven.media.closed.is_set()


async def test_no_code_path_pushes_a_system_or_developer_message_after_the_first():
    pushes = Pushes()
    script = FakeScript(
        transcripts=["billing", "kal", "theek hai"],
        replies=[
            FakeTurn(tool=("save_answers", {"reason": "billing"})),
            FakeTurn(tool=("go_reason_known", {})),
            FakeTurn("kaunsa din?"),
            FakeTurn(tool=("save_answers", {"callback_day": "2026-10-12"})),
            FakeTurn(tool=("go_done", {})),
            FakeTurn("dhanyavaad."),
            FakeTurn(tool=("end_call", {"reason": "goals_met"})),
        ],
    )

    async def watch(driven: Driven) -> None:
        driven.handle.worker.add_observer(pushes)

    async def caller(driven: Driven) -> None:
        media = driven.media
        for name, after in (("haan_bataiye", 3), ("ji", 6), ("theek_hai", 7)):
            await media.send_silence(0.3)
            await media.send_audio(clip(name))
            for _ in range(50):
                if len(script.requests) >= after:
                    break
                await media.send_silence(0.2)
        await until_closed(driven)

    driven = await drive(FLOW, script, caller, on_connected=watch)
    assert len(script.requests) == 7 and driven.ends == ["goals_met"]
    assert script.summaries == [load_platform_texts().summary_prompt]
    assert [event.payload["node"] for event in driven.record.events if event.type == "node_enter"] == [
        "intake",
        "details",
        "wrap",
    ]
    settings = [frame for frame in pushes.frames if isinstance(frame, LLMUpdateSettingsFrame)]
    instructions = [frame.delta.system_instruction for frame in settings if frame.delta is not None]
    assert instructions in ([], [FLOW.flow.role_message])
    appended = [
        message
        for frame in pushes.frames
        if isinstance(frame, (LLMMessagesAppendFrame, LLMMessagesUpdateFrame))
        for message in frame.messages
    ]
    assert appended and {message["role"] for message in appended if isinstance(message, dict)} <= {"user", "assistant"}
    roles = {message["role"] for request in script.requests for message in request.messages}
    assert roles <= {"user", "assistant", "tool"}
    assert {request.system for request in script.requests} == {FLOW.flow.role_message}


def test_decline_recording_is_absent_when_recording_is_off():
    plan = compile_call(compile_inputs(recording_default="off"))
    assert plan.policies.recording is False
    for node in flow_nodes(plan, Tools(plan)).values():
        names = [f.name for f in node.get("functions", []) if isinstance(f, FlowsFunctionSchema)]
        assert "end_call" in names and "decline_recording" not in names
