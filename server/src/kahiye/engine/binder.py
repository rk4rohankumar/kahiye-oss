from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal, Protocol

from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.flows import (
    NO_RESPONSE,
    ActionConfig,
    ContextStrategy,
    ContextStrategyConfig,
    FlowArgs,
    FlowManager,
    FlowsFunctionSchema,
    NodeConfig,
)
from pipecat.frames.frames import LLMSummarizeContextFrame
from pipecat.processors.aggregators.llm_context import LLMContextMessage
from pipecat.utils.context.llm_context_summarization import LLMContextSummaryConfig
from pydantic import StringConstraints, ValidationError, create_model

from kahiye.compiler import load_platform_texts, platform_note_text
from kahiye.contracts import CompiledCall, Locale
from kahiye.contracts.compiled import FlowNode, FunctionSpec

FAREWELL_NODE = "farewell"
TAKE_MESSAGE = "take_message"
SUMMARY_KEEP_LAST = 4
SUMMARY_MAX_TOKENS = 400
SILENT = frozenset({"opted_out", "recording_declined", "transferring", "escalated", "ending", "already_ending"})
Handler = Callable[[FlowArgs, FlowManager], Awaitable[Any]]


class CallTools(Protocol):
    def locale(self) -> Locale: ...

    def end_call(self, reason: str) -> bool: ...

    async def opt_out(self, source: str) -> dict[str, Any]: ...

    async def decline_recording(self, source: str) -> dict[str, Any]: ...

    async def switch_language(self, locale: Locale) -> dict[str, Any]: ...

    async def transfer(self, target_label: str) -> dict[str, Any]: ...

    async def escalate(self, reason: str | None, phrase: str | None, source: str) -> dict[str, Any]: ...

    def record_event(self, type: str, payload: dict[str, Any]) -> None: ...

    async def confirm_identity(self, candidate: int | None) -> None: ...


class BasicTools:
    def __init__(
        self,
        compiled: CompiledCall,
        record: Callable[[str, dict[str, Any]], object],
        on_end_call: Callable[[str], object],
    ):
        self.compiled, self.record, self.on_end_call = compiled, record, on_end_call
        self.ended = False

    def locale(self) -> Locale:
        return self.compiled.language.pinned

    def end_call(self, reason: str) -> bool:
        if self.ended:
            return False
        self.ended = True
        self.on_end_call(reason)
        return True

    def record_event(self, type: str, payload: dict[str, Any]) -> None:
        self.record(type, payload)

    async def unavailable(self, name: str) -> dict[str, Any]:
        self.record_event("tool_call", {"name": name, "status": "unavailable"})
        return {"status": "unavailable"}

    async def opt_out(self, source: str) -> dict[str, Any]:
        return await self.unavailable("opt_out")

    async def decline_recording(self, source: str) -> dict[str, Any]:
        return await self.unavailable("decline_recording")

    async def switch_language(self, locale: Locale) -> dict[str, Any]:
        return await self.unavailable("switch_language")

    async def transfer(self, target_label: str) -> dict[str, Any]:
        return await self.unavailable("transfer_to_human")

    async def escalate(self, reason: str | None, phrase: str | None, source: str) -> dict[str, Any]:
        return await self.unavailable("escalate")

    async def confirm_identity(self, candidate: int | None) -> None:
        return None


def escape_braces(text: str) -> str:
    return text.replace("{{", "\\{{")


def farewell_node(text: str) -> NodeConfig:
    return {
        "name": FAREWELL_NODE,
        "task_messages": [],
        "respond_immediately": False,
        "pre_actions": [{"type": "end_conversation", "text": text, "append_text_to_context": False}],
    }


def platform_note(kind: str, text: str) -> LLMContextMessage:
    return {"role": "user", "content": [{"type": "text", "text": platform_note_text(kind, text)}]}


def tool_dict(spec: FunctionSpec) -> dict[str, Any]:
    return FunctionSchema(spec.name, spec.description, spec.properties, spec.required).to_default_dict()


def expected_context_initial(compiled: CompiledCall) -> dict[str, Any]:
    node = compiled.flow.nodes[compiled.flow.initial_node]
    return {
        "system": compiled.flow.role_message,
        "messages": [message.model_dump() for message in node.task_messages],
        "tools": [tool_dict(spec) for spec in node.functions],
    }


def answers_model(spec: FunctionSpec) -> type:
    fields: dict[str, Any] = {}
    for key, schema in spec.properties.items():
        if "enum" in schema:
            kind: Any = Literal[tuple(schema["enum"])]
        elif schema.get("format") == "date":
            kind = date
        elif "pattern" in schema:
            kind = Annotated[str, StringConstraints(pattern=schema["pattern"])]
        else:
            kind = {"string": str, "number": float, "boolean": bool}[schema["type"]]
        fields[key] = (kind | None, None)
    return create_model(f"{spec.name}_answers", __config__={"extra": "forbid"}, **fields)


def candidate_entries(compiled: CompiledCall, count: int) -> list[str]:
    names = [name for name in compiled.flow.nodes if name not in ("verify_identity", TAKE_MESSAGE)]
    return [next(n for n in names if n == f"main_{i}" or n.endswith(f"__c{i}")) for i in range(1, count + 1)]


class Binder:
    def __init__(self, compiled: CompiledCall, tools: CallTools):
        self.compiled, self.tools = compiled, tools
        self.required = {field.key for field in compiled.extraction.fields if field.required}
        self.nodes: dict[str, NodeConfig] = {}

    def build(self) -> dict[str, NodeConfig]:
        flow, unknown = self.compiled.flow, []
        for name, node in flow.nodes.items():
            self.nodes[name] = self.node(name, node, unknown)
        if unknown:
            raise ValueError(f"no handler for functions {sorted(set(unknown))}")
        entry = self.nodes[flow.initial_node]
        entry["role_message"] = escape_braces(flow.role_message)
        entry["respond_immediately"] = False
        return self.nodes

    def node(self, name: str, node: FlowNode, unknown: list[str]) -> NodeConfig:
        pre_actions: list[ActionConfig] = [{"type": f"node_enter:{name}", "handler": self.node_enter}]
        if node.context_strategy == "summarize":
            pre_actions.append({"type": "summarize", "handler": summarize})
        functions = []
        for spec in node.functions:
            if (handler := self.handler(name, spec)) is None:
                unknown.append(spec.name)
                continue
            functions.append(
                FlowsFunctionSchema(
                    name=spec.name,
                    description=spec.description,
                    properties=spec.properties,
                    required=spec.required,
                    handler=handler,
                    cancel_on_interruption=True,
                )
            )
        return {
            "name": name,
            "task_messages": [
                {"role": message.role, "content": escape_braces(message.content)} for message in node.task_messages
            ],
            "functions": functions,
            "pre_actions": pre_actions,
            "context_strategy": ContextStrategyConfig(strategy=ContextStrategy.APPEND),
            "respond_immediately": True,
        }

    async def node_enter(self, action: dict[str, Any], flow_manager: FlowManager) -> None:
        self.tools.record_event("node_enter", {"node": action["type"].removeprefix("node_enter:")})

    def handler(self, node: str, spec: FunctionSpec) -> Handler | None:
        tools, name = self.tools, spec.name
        if name == "end_call":
            if node != TAKE_MESSAGE:
                return self.ending(lambda args, flow: str(args.get("reason", "other")), node)
            return self.ending(lambda args, flow: "identity_denied" if flow.state.get("denied") else "message_taken")
        if name == "wrong_number":
            return self.ending(lambda args, flow: "wrong_number")
        if name == "identity_denied":
            return self.identity_denied(spec)
        if name == "identity_confirmed":
            return self.identity_confirmed(spec)
        if name.startswith("go_"):
            return self.go(spec)
        if name == "save_answers":
            return self.save_answers(node, spec)
        actions: dict[str, Callable[[FlowArgs], Awaitable[dict[str, Any]]]] = {
            "opt_out": lambda args: tools.opt_out("tool"),
            "decline_recording": lambda args: tools.decline_recording("tool"),
            "switch_language": lambda args: tools.switch_language(args["locale"]),
            "transfer_to_human": lambda args: tools.transfer(args["target"]),
            "escalate": lambda args: tools.escalate(args.get("reason"), None, "tool"),
        }
        if (action := actions.get(name)) is None:
            return None

        async def run(args: FlowArgs, flow_manager: FlowManager) -> Any:
            result = await action(args)
            return (result, NO_RESPONSE) if result.get("status") in SILENT else result

        return run

    def farewell(self) -> NodeConfig:
        return farewell_node(self.compiled.fixed_texts[self.tools.locale()]["farewell"].text)

    def ending(self, reason: Callable[[FlowArgs, FlowManager], str], node: str | None = None) -> Handler:
        fields = self.node_fields(node) if node is not None else []

        async def end(args: FlowArgs, flow_manager: FlowManager) -> Any:
            if not self.tools.end_call(reason(args, flow_manager)):
                return {"status": "already_ending"}, NO_RESPONSE
            saved = flow_manager.state.get("fields", {})
            if missing := [key for key in fields if key not in saved]:
                required = [key for key in missing if key in self.required]
                self.tools.record_event(
                    "fields_missing", {"node": node, "missing": missing, "missing_required": required}
                )
            return {"status": "ending"}, self.farewell()

        return end

    def node_fields(self, node: str) -> list[str]:
        specs = self.compiled.flow.nodes[node].functions
        return [key for spec in specs if spec.name == "save_answers" for key in spec.properties]

    def identity_denied(self, spec: FunctionSpec) -> Handler:
        if spec.transition_to is None:
            return self.ending(lambda args, flow: "identity_denied")

        async def denied(args: FlowArgs, flow_manager: FlowManager) -> Any:
            flow_manager.state["denied"] = True
            return {"status": "ok"}, self.nodes[TAKE_MESSAGE]

        return denied

    def identity_confirmed(self, spec: FunctionSpec) -> Handler:
        if spec.transition_to is not None:
            target = spec.transition_to

            async def single(args: FlowArgs, flow_manager: FlowManager) -> Any:
                await self.tools.confirm_identity(None)
                return await self.transition(target)

            return single
        entries = candidate_entries(self.compiled, len(spec.properties["candidate"]["enum"]))
        choices = {str(index): (index, entry) for index, entry in enumerate(entries, 1)}

        async def confirmed(args: FlowArgs, flow_manager: FlowManager) -> Any:
            if (choice := choices.get(str(args.get("candidate")))) is None:
                return {"status": "invalid"}
            await self.tools.confirm_identity(choice[0])
            return await self.transition(choice[1])

        return confirmed

    async def transition(self, target: str) -> Any:
        return {"status": "ok"}, self.nodes[target]

    def go(self, spec: FunctionSpec) -> Handler:
        assert spec.transition_to is not None
        target, needs = spec.transition_to, spec.requires_fields

        async def go(args: FlowArgs, flow_manager: FlowManager) -> Any:
            saved = flow_manager.state.get("fields", {})
            if missing := [key for key in needs if key not in saved]:
                return {"status": "missing", "missing": missing}
            return {"status": "ok"}, self.nodes[target]

        return go

    def save_answers(self, node: str, spec: FunctionSpec) -> Handler:
        model, message = answers_model(spec), node == TAKE_MESSAGE
        required = sorted(self.required & set(spec.properties))

        async def save(args: FlowArgs, flow_manager: FlowManager) -> dict[str, Any]:
            try:
                answers = model.model_validate(args).model_dump(mode="json", exclude_none=True)
            except ValidationError as err:
                errors = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in err.errors()]
                return {"status": "invalid", "errors": errors}
            fields = flow_manager.state.setdefault("fields", {})
            target = fields.setdefault("message", {}) if message else fields
            target |= answers
            saved, missing = sorted(answers), [key for key in required if key not in fields]
            self.tools.record_event("answers_saved", {"node": node, "keys": saved, "missing_required": missing})
            return {"saved": saved, "missing_required": missing}

        return save


async def summarize(action: dict[str, Any], flow_manager: FlowManager) -> None:
    config = LLMContextSummaryConfig(
        target_context_tokens=SUMMARY_MAX_TOKENS,
        min_messages_after_summary=SUMMARY_KEEP_LAST,
        summarization_prompt=load_platform_texts().summary_prompt,
    )
    await flow_manager.worker.queue_frame(LLMSummarizeContextFrame(config=config))


def flow_nodes(compiled: CompiledCall, tools: CallTools) -> dict[str, NodeConfig]:
    return Binder(compiled, tools).build()


def entry_node(compiled: CompiledCall, tools: CallTools) -> NodeConfig:
    return flow_nodes(compiled, tools)[compiled.flow.initial_node]
