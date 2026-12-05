import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from compile_fixtures import compile_inputs
from pipecat.flows import FlowsFunctionSchema

from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.contracts.callsetup import CalleeCandidate
from kahiye.engine.binder import BasicTools, flow_nodes

ASHA = CalleeCandidate(contact_id=UUID(int=1), name="Asha Verma", first_name="Asha")
RAVI = CalleeCandidate(contact_id=UUID(int=2), name="Ravi Kumar", first_name="Ravi")
KNOWN = CalleeContext(source="lookup", lookup_outcome="matched", contact_id=UUID(int=1), name="Asha Verma")
AMBIGUOUS = CalleeContext(source="lookup", lookup_outcome="ambiguous", ambiguous=True, candidates=[ASHA, RAVI])


def gate_plan(callee: CalleeContext) -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {"memory": {"read": True}}
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(agent), callee=callee))


class OrderedTools(BasicTools):
    def __init__(self, compiled: CompiledCall):
        super().__init__(compiled, lambda kind, payload: None, lambda reason: None)
        self.order: list[Any] = []

    async def confirm_identity(self, candidate: int | None) -> None:
        self.order.append(("confirm_started", candidate))
        await asyncio.sleep(0.01)
        self.order.append(("confirm_done", candidate))


def confirmed(compiled: CompiledCall, tools: OrderedTools) -> Any:
    nodes = flow_nodes(compiled, tools)
    function = next(
        f
        for f in nodes["verify_identity"].get("functions", [])
        if isinstance(f, FlowsFunctionSchema) and f.name == "identity_confirmed"
    )
    return nodes, function.handler


def manager() -> Any:
    return SimpleNamespace(state={})


async def test_identity_confirmed_handler_awaits_confirm_before_transition():
    plan = gate_plan(AMBIGUOUS)
    tools = OrderedTools(plan)
    nodes, handler = confirmed(plan, tools)
    result = await handler({"candidate": "2"}, manager())
    tools.order.append("transition")
    assert result == ({"status": "ok"}, nodes["main_2"])
    assert tools.order == [("confirm_started", 2), ("confirm_done", 2), "transition"]


async def test_single_callee_gate_confirms_with_no_candidate():
    plan = gate_plan(KNOWN)
    tools = OrderedTools(plan)
    nodes, handler = confirmed(plan, tools)
    assert await handler({}, manager()) == ({"status": "ok"}, nodes["main"])
    assert tools.order == [("confirm_started", None), ("confirm_done", None)]


async def test_an_invalid_candidate_confirms_nothing():
    plan = gate_plan(AMBIGUOUS)
    tools = OrderedTools(plan)
    _, handler = confirmed(plan, tools)
    assert await handler({"candidate": "3"}, manager()) == {"status": "invalid"}
    assert tools.order == []


async def test_basic_tools_confirm_identity_is_a_noop():
    plan = gate_plan(AMBIGUOUS)
    events: list[tuple[str, dict[str, Any]]] = []
    tools = BasicTools(plan, lambda kind, payload: events.append((kind, payload)), lambda reason: None)
    assert await tools.confirm_identity(2) is None
    assert events == []
