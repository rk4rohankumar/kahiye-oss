from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from kahiye.contracts import AgentConfig, CalleeContext, Locale, StepTool
from kahiye.contracts.agent import Exit, FieldDef
from kahiye.contracts.compiled import FlowNode, FunctionSpec, TaskMessage

CALL_CONNECTED = "<call connected>"
MAX_CANDIDATES = 3
END_CALL_REASONS = ("goals_met", "callee_request", "wrong_number", "other")
END_CALL = FunctionSpec(
    name="end_call",
    description="End the call. The platform then says goodbye and hangs up.",
    properties={
        "reason": {"type": "string", "enum": list(END_CALL_REASONS)},
        "note": {"type": "string", "maxLength": 200},
    },
    required=["reason"],
)
OPT_OUT = FunctionSpec(
    name="opt_out",
    description="The caller asks not to be called again. The platform records it, confirms and ends the call.",
)
DECLINE_RECORDING = FunctionSpec(
    name="decline_recording",
    description="The caller asks not to be recorded. The platform stops and deletes the recording; the call continues.",
)
E164_PATTERN = r"^\+[1-9]\d{7,14}$"
JSON_TYPES: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date"},
    "phone": {"type": "string", "pattern": E164_PATTERN},
}
MESSAGE_FIELDS = [
    FieldDef(key="caller_name", type="string", description="The caller's name"),
    FieldDef(key="callback_e164", type="phone", description="The number to call back; default to the caller ID"),
    FieldDef(key="text", type="string", description="The message, in the caller's words"),
    FieldDef(key="urgent_hint", type="boolean", description="True when the caller says it is urgent"),
]


@dataclass(frozen=True)
class Builtins:
    escalate: bool
    decline_recording: bool
    transfer_labels: tuple[str, ...]
    switch_locales: tuple[Locale, ...]


def identity_check(agent: AgentConfig) -> Literal["none", "name_confirm"]:
    return agent.identity.check or ("name_confirm" if agent.memory.read or agent.memory.write else "none")


def known(callee: CalleeContext) -> bool:
    return callee.contact_id is not None and callee.source != "none"


def candidate_node(name: str, index: int, count: int) -> str:
    if count == 1:
        return name
    return f"main_{index}" if name == "main" else f"{name}__c{index}"


def platform_note_text(kind: str, text: str) -> str:
    return f'<platform_note kind="{kind}">{text}</platform_note>'


def escalate_spec() -> FunctionSpec:
    return FunctionSpec(
        name="escalate",
        description="The caller describes an emergency. The platform gets them help at once.",
        properties={"reason": {"type": "string", "maxLength": 200}},
        required=["reason"],
    )


def transfer_spec(labels: Sequence[str]) -> FunctionSpec:
    return FunctionSpec(
        name="transfer_to_human",
        description=(
            "Connect the caller to a person. Use only when the caller asks for a person or the instructions say so."
        ),
        properties={"target": {"type": "string", "enum": list(labels)}},
        required=["target"],
    )


def switch_language_spec(locales: Sequence[Locale]) -> FunctionSpec:
    return FunctionSpec(
        name="switch_language",
        description=(
            "Switch the conversation, and the voice, to another language. Call it first whenever the caller asks to"
            " talk in another of these languages (for example 'English please') or clearly prefers it, and reply in"
            " that language only after calling it. Never reply in another language without calling it."
        ),
        properties={"locale": {"type": "string", "enum": list(locales)}},
        required=["locale"],
    )


def save_answers_spec(fields: Iterable[FieldDef]) -> FunctionSpec:
    properties = {}
    for field in fields:
        schema = {"type": "string", "enum": field.enum_values} if field.type == "enum" else dict(JSON_TYPES[field.type])
        properties[field.key] = schema | ({"description": field.description} if field.description else {})
    return FunctionSpec(
        name="save_answers",
        description="Save the caller's answers as soon as they give them. Pass only the fields you learned.",
        properties=properties,
    )


def go_spec(exit: Exit, target: str) -> FunctionSpec:
    description = (
        f"Call as soon as this is true: {exit.description.strip().rstrip('.')}. The platform then starts the next step."
        " Do not ask the next step's questions yourself."
    )
    return FunctionSpec(
        name=f"go_{exit.name}", description=description, transition_to=target, requires_fields=exit.requires_fields
    )


def builtins_for(builtins: Builtins, tools: Iterable[StepTool] = ()) -> list[FunctionSpec]:
    specs = [END_CALL, OPT_OUT]
    if builtins.escalate:
        specs.append(escalate_spec())
    if builtins.decline_recording:
        specs.append(DECLINE_RECORDING)
    if "transfer_to_human" in tools and builtins.transfer_labels:
        specs.append(transfer_spec(builtins.transfer_labels))
    if "switch_language" in tools and builtins.switch_locales:
        specs.append(switch_language_spec(builtins.switch_locales))
    return specs


def take_message_node(task: str, prompt: str, builtins: Builtins) -> FlowNode:
    return FlowNode(
        task_messages=[
            TaskMessage(role="user", content=platform_note_text("node", task)),
            TaskMessage(role="assistant", content=prompt),
        ],
        functions=[*builtins_for(builtins), save_answers_spec(MESSAGE_FIELDS)],
        pre_identity=True,
    )


def verify_identity_node(
    task: str, opener: TaskMessage, entries: Sequence[str], take_message: bool, builtins: Builtins
) -> FlowNode:
    if len(entries) == 1:
        confirmed = FunctionSpec(
            name="identity_confirmed",
            description="The caller confirmed they are the person you asked for.",
            transition_to=entries[0],
        )
    else:
        candidate = {
            "type": "string",
            "enum": [str(index) for index in range(1, len(entries) + 1)],
            "description": "The position of the confirmed name in the list you asked about, counting from 1",
        }
        confirmed = FunctionSpec(
            name="identity_confirmed",
            description="The caller confirmed they are one of the people you asked for.",
            properties={"candidate": candidate},
            required=["candidate"],
        )
    denied = FunctionSpec(
        name="identity_denied",
        description="The caller says they are not the person you asked for.",
        transition_to="take_message" if take_message else None,
    )
    wrong_number = FunctionSpec(name="wrong_number", description="The caller says this is the wrong number.")
    return FlowNode(
        task_messages=[
            TaskMessage(role="user", content=f"{platform_note_text('node', task)}\n\n{CALL_CONNECTED}"),
            opener,
        ],
        functions=[confirmed, denied, wrong_number, *builtins_for(builtins)],
        pre_identity=True,
    )
