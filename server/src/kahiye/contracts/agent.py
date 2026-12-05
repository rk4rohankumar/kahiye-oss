from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from kahiye.contracts.common import (
    E164,
    HAIKU,
    SONNET,
    Contract,
    HoursWindow,
    Identifier,
    LlmModel,
    Locale,
    Purpose,
    StepTool,
    TurnProfileRef,
    first_duplicate,
    require_unique,
)

RESERVED_STEPS = frozenset({"main", "verify_identity", "take_message"})


class Languages(Contract):
    default: Locale
    allowed: list[Locale] = Field(min_length=1)
    code_switch: Literal["none", "hinglish"] = "none"

    @model_validator(mode="after")
    def _check(self) -> Self:
        require_unique(self.allowed, "allowed locales")
        if self.default not in self.allowed:
            raise ValueError(f"default locale {self.default} is not allowed")
        return self


class VariableDef(Contract):
    key: Identifier
    type: Literal["string", "number", "boolean"]
    default: str | int | float | bool | None = None
    required: bool = False
    description: str = ""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.default is not None and not _is_type(self.default, self.type):
            raise ValueError(f"variable {self.key} default does not match type {self.type}")
        return self


def _is_type(value: str | int | float | bool, type_: Literal["string", "number", "boolean"]) -> bool:
    if isinstance(value, bool):
        return type_ == "boolean"
    return isinstance(value, str) if type_ == "string" else type_ == "number" and isinstance(value, int | float)


class Goal(Contract):
    id: Identifier
    text: str
    required: bool = True


class Exit(Contract):
    name: Identifier
    description: str
    to: str
    requires_fields: list[Identifier] = []


class FlowStep(Contract):
    instructions: str
    tools: list[StepTool] = []
    fields: list[Identifier] = []
    exits: list[Exit] = []
    context_strategy: Literal["append", "summarize"] = "append"


class Flow(Contract):
    initial: Identifier
    nodes: dict[Identifier, FlowStep] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if reserved := sorted(RESERVED_STEPS & self.nodes.keys()):
            raise ValueError(f"reserved step ids: {', '.join(reserved)}")
        if self.initial not in self.nodes:
            raise ValueError(f"initial step {self.initial} is not a step")
        for step_id, step in self.nodes.items():
            if tool := first_duplicate(step.tools):
                raise ValueError(f"step {step_id} lists tool {tool} twice")
            require_unique((exit.name for exit in step.exits), f"exit names in step {step_id}")
            for exit in step.exits:
                if exit.to not in self.nodes and exit.to != "take_message":
                    raise ValueError(f"exit {exit.name} of step {step_id} goes to unknown step {exit.to}")
        return self


class BuiltinToggles(Contract):
    transfer_to_human: bool = False
    switch_language: bool = False
    schedule_callback: bool = False
    send_link: bool = False


class AgentTools(Contract):
    tenant: list[UUID] = []
    builtins: BuiltinToggles = Field(default_factory=BuiltinToggles)


class SendLinkTemplate(Contract):
    key: Identifier
    channel: Literal["sms", "whatsapp"]
    dlt_template_id: str | None = None
    text: str
    url: str


class FieldDef(Contract):
    key: Identifier
    type: Literal["string", "number", "boolean", "enum", "date", "phone"]
    enum_values: list[str] = []
    description: str = ""
    required: bool = False
    collect_in_call: bool = False
    trend: bool = False
    memory_visible: bool = False
    pii: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.key == "message":
            raise ValueError("field key message is reserved for the take-message node")
        if bool(self.enum_values) != (self.type == "enum"):
            raise ValueError("enum_values must be set exactly when type is enum")
        return self


class Outcome(Contract):
    key: Identifier
    description: str = ""


class Opening(Contract):
    mode: Literal["agent_first", "wait_for_user"] | None = None
    wait_s: float | None = Field(default=None, ge=0)


class Identity(Contract):
    check: Literal["none", "name_confirm"] | None = None
    on_denied: Literal["end_call", "take_message"] = "end_call"


class MemoryPolicy(Contract):
    read: bool = False
    write: bool = False


class Voicemail(Contract):
    action: Literal["hangup", "leave_message"] = "hangup"
    text: dict[Locale, str] = {}


class TransferTarget(Contract):
    label: str = Field(min_length=1)
    e164: E164
    hours: Literal["24x7"] | HoursWindow = "24x7"
    urgent: bool = False


class Transfer(Contract):
    targets: list[TransferTarget] = []

    @model_validator(mode="after")
    def _check(self) -> Self:
        require_unique((target.label for target in self.targets), "transfer labels")
        return self


class Escalation(Contract):
    enabled: bool = False
    warm_transfer: bool = True
    notify_sms: bool = False
    extra_phrases: dict[Locale, list[str]] = {}


class Limits(Contract):
    max_duration_s: int = Field(default=600, gt=0)
    silence_probe_s: int = Field(default=8, gt=0)
    max_probes: int = Field(default=2, ge=0)


class AgentLlm(Contract):
    model: LlmModel = "claude-haiku-4-5"
    max_tokens: int = Field(default=200, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=1)
    effort: Literal["low"] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.model == HAIKU and self.effort is not None:
            raise ValueError(f"{HAIKU} does not accept effort")
        if self.model == SONNET and self.temperature is not None:
            raise ValueError(f"{SONNET} does not accept temperature")
        return self


class AgentStt(Contract):
    prompt: str = ""


class AgentConfig(Contract):
    schema_version: Literal[1] = 1
    purpose: Purpose
    disclosure_purpose: dict[Locale, str]
    directions: list[Literal["inbound", "outbound"]] = Field(min_length=1)
    mode: Literal["simple", "flow"]
    languages: Languages
    instructions: str
    post_identity_context: str = ""
    variables: list[VariableDef] = []
    disclosure_template: dict[Locale, str] = {}
    goals: list[Goal] = []
    flow: Flow | None = None
    tools: AgentTools = Field(default_factory=AgentTools)
    send_link_templates: list[SendLinkTemplate] = []
    fields: list[FieldDef] = []
    outcomes: list[Outcome] = []
    opening: Opening = Field(default_factory=Opening)
    identity: Identity = Field(default_factory=Identity)
    recording: Literal["tenant_default", "on", "off"] = "tenant_default"
    memory: MemoryPolicy = Field(default_factory=MemoryPolicy)
    voicemail: Voicemail = Field(default_factory=Voicemail)
    transfer: Transfer = Field(default_factory=Transfer)
    escalation: Escalation = Field(default_factory=Escalation)
    limits: Limits = Field(default_factory=Limits)
    llm: AgentLlm = Field(default_factory=AgentLlm)
    stt: AgentStt = Field(default_factory=AgentStt)
    turn_profile: TurnProfileRef | None = None
    default_persona_id: UUID

    @model_validator(mode="after")
    def _check(self) -> Self:
        require_unique(self.directions, "directions")
        if missing := sorted(set(self.languages.allowed) - self.disclosure_purpose.keys()):
            raise ValueError(f"disclosure_purpose is missing {', '.join(missing)}")
        if (self.flow is not None) != (self.mode == "flow"):
            raise ValueError("flow must be set exactly when mode is flow")
        require_unique((v.key for v in self.variables), "variable keys")
        require_unique((g.id for g in self.goals), "goal ids")
        require_unique((f.key for f in self.fields), "field keys")
        require_unique((o.key for o in self.outcomes), "outcome keys")
        require_unique((t.key for t in self.send_link_templates), "send_link_template keys")
        if self.flow is not None:
            used = {key for step in self.flow.nodes.values() for key in step.fields}
            used |= {key for step in self.flow.nodes.values() for exit in step.exits for key in exit.requires_fields}
            if undeclared := sorted(used - {f.key for f in self.fields}):
                raise ValueError(f"flow uses undeclared fields: {', '.join(undeclared)}")
            for step_id, step in self.flow.nodes.items():
                for tool in step.tools:
                    if not getattr(self.tools.builtins, tool):
                        raise ValueError(f"step {step_id} uses {tool} but tools.builtins.{tool} is off")
        return self
