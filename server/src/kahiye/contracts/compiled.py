from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from kahiye.contracts.agent import FieldDef, Limits, MemoryPolicy, Outcome
from kahiye.contracts.common import (
    E164,
    HAIKU,
    SONNET,
    Contract,
    Direction,
    FixedTextKey,
    LlmModel,
    Locale,
    Purpose,
    first_duplicate,
    omit_false,
    omit_none,
    omit_true,
)
from kahiye.contracts.faults import Faults
from kahiye.contracts.hashing import config_hash
from kahiye.contracts.persona import FallbackVoice, Voice
from kahiye.contracts.turn_profile import TurnProfile

FLOW_INTERNAL = frozenset({"identity_confirmed", "identity_denied", "wrong_number"})


class CallInfo(Contract):
    id: UUID
    tenant_id: UUID
    direction: Direction
    is_test: bool = False
    contact_id: UUID | None = None
    candidates: list[UUID] = Field(default=[], max_length=3)


class Versions(Contract):
    agent_version_id: UUID | None = None
    agent_draft_revision: int | None = None
    persona_version_id: UUID
    ruleset_version: int | None = None
    memory_digest_version: int | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.agent_version_id is None) == (self.agent_draft_revision is None):
            raise ValueError("set exactly one of agent_version_id and agent_draft_revision")
        return self


class LanguagePlan(Contract):
    pinned: Locale
    allowed: list[Locale]
    code_switch: Literal["none", "hinglish"]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.pinned not in self.allowed:
            raise ValueError(f"pinned locale {self.pinned} is not allowed")
        return self


class FixedText(Contract):
    text: str
    audio_key: str | None = None


class TaskMessage(Contract):
    role: Literal["user", "assistant"]
    content: str


class FunctionSpec(Contract):
    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    description: str
    properties: dict[str, Any] = {}
    required: list[str] = []
    strict: bool = False
    transition_to: str | None = None
    requires_fields: list[str] = []


class FlowNode(Contract):
    task_messages: list[TaskMessage]
    functions: list[FunctionSpec] = []
    context_strategy: Literal["append", "summarize"] = "append"
    pre_identity: bool


class FlowPlan(Contract):
    role_message: str
    initial_node: str
    nodes: dict[str, FlowNode] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.initial_node not in self.nodes:
            raise ValueError(f"initial_node {self.initial_node} is not a node")
        for name, node in self.nodes.items():
            for function in node.functions:
                if function.transition_to is not None and function.transition_to not in self.nodes:
                    raise ValueError(
                        f"function {function.name} of node {name} transitions to unknown node {function.transition_to}"
                    )
        return self


class ResultMapping(Contract):
    mode: Literal["full", "jmespath", "none"]
    expression: str | None = None
    max_chars: int | None = None


class TenantToolExecutor(Contract):
    url: str
    timeout_ms: int = Field(default=3000, gt=0, le=8000)
    result_mapping: ResultMapping
    auth_secret_id: UUID | None = None
    signing_secret_ids: list[UUID] = []
    side_effect: bool


class ToolSpec(Contract):
    name: str
    kind: Literal["builtin", "tenant"]
    executor: TenantToolExecutor | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.executor is not None) != (self.kind == "tenant"):
            raise ValueError("executor must be set exactly when kind is tenant")
        return self


class SttPlan(Contract):
    provider: Literal["sarvam"] = "sarvam"
    model: Literal["saaras:v4"] = "saaras:v4"
    language_code: Locale
    mode: Literal["codemix"] = "codemix"
    prompt: str = ""


class LlmParams(Contract):
    model: LlmModel
    max_tokens: int = Field(default=200, gt=0)
    temperature: float | None = None
    effort: Literal["low", "medium", "high"] | None = None
    thinking: Literal["disabled", "adaptive_low"] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.model == HAIKU and (self.effort is not None or self.thinking is not None):
            raise ValueError(f"{HAIKU} does not accept effort or thinking")
        if self.model == SONNET and self.effort != "low":
            raise ValueError(f"{SONNET} needs effort low")
        if self.model == SONNET and self.thinking is None:
            raise ValueError(f"{SONNET} needs thinking")
        if self.model == SONNET and self.temperature is not None:
            raise ValueError(f"{SONNET} does not accept temperature")
        return self


class LlmPlan(Contract):
    primary: LlmParams
    fallbacks: list[LlmParams] = []
    ttft_watchdog_s: float = 3.5


class Providers(Contract):
    stt: SttPlan
    tts: dict[Locale, Voice] = Field(min_length=1)
    tts_fallback: FallbackVoice | None = None
    llm: LlmPlan


class CompiledTurnProfile(Contract):
    name: str
    version: int
    config: TurnProfile
    hash: Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.name, self.version) != (self.config.name, self.config.version):
            raise ValueError("name and version must match config")
        if self.hash != config_hash(self.config):
            raise ValueError("hash does not match config")
        return self


class PhraseSet(Contract):
    phrases: dict[Locale, list[str]] = {}


class PolicyEscalation(PhraseSet):
    enabled: bool = Field(default=False, exclude_if=omit_false)
    warm_transfer: bool = Field(default=True, exclude_if=omit_true)


class PolicyOpening(Contract):
    mode: Literal["agent_first", "wait_for_user"]
    wait_s: float = Field(ge=0)


class PolicyIdentity(Contract):
    check: Literal["none", "name_confirm"] = "none"
    on_denied: Literal["end_call", "take_message"] = "end_call"


class PolicyVoicemail(Contract):
    action: Literal["hangup", "leave_message"] = "hangup"


class PolicyTransferTarget(Contract):
    label: str = Field(min_length=1)
    e164: E164
    urgent: bool = False


class PolicyTransfer(Contract):
    targets: list[PolicyTransferTarget] = []


class Policies(Contract):
    recording: bool
    memory: MemoryPolicy = Field(default_factory=MemoryPolicy)
    identity: PolicyIdentity = Field(default_factory=PolicyIdentity)
    voicemail: PolicyVoicemail = Field(default_factory=PolicyVoicemail)
    transfer: PolicyTransfer = Field(default_factory=PolicyTransfer)
    escalation: PolicyEscalation = Field(default_factory=PolicyEscalation)
    opt_out: PhraseSet = Field(default_factory=PhraseSet)
    decline_recording: PhraseSet = Field(default_factory=PhraseSet)
    limits: Limits
    faults: Faults | None = None
    backchannels: list[str] = Field(default_factory=list, exclude_if=lambda words: not words)
    opening: PolicyOpening | None = Field(default=None, exclude_if=omit_none)


class Extraction(Contract):
    fields: list[FieldDef] = []
    outcomes: list[Outcome] = []


class CompliancePlan(Contract):
    disclosure_template_version: str
    recording: bool
    purpose: Purpose


class CompiledCall(Contract):
    plan_schema_version: Literal[1] = 1
    call: CallInfo
    versions: Versions
    language: LanguagePlan
    fixed_texts: dict[Locale, dict[FixedTextKey, FixedText]]
    flow: FlowPlan
    tools: list[ToolSpec] = []
    providers: Providers
    turn_profile: CompiledTurnProfile
    policies: Policies
    extraction: Extraction = Field(default_factory=Extraction)
    compliance: CompliancePlan

    @model_validator(mode="after")
    def _blocks_agree(self) -> Self:
        tools = [tool.name for tool in self.tools]
        if tool := first_duplicate(tools):
            raise ValueError(f"tool {tool} is listed twice")
        for node_name, node in self.flow.nodes.items():
            functions = [function.name for function in node.functions]
            if function := first_duplicate(functions):
                raise ValueError(f"node {node_name} lists function {function} twice")
            for function in functions:
                if function not in tools and function not in FLOW_INTERNAL and not function.startswith("go_"):
                    raise ValueError(f"node {node_name} offers {function}, which is not in tools")
        if set(self.providers.tts) != set(self.language.allowed):
            raise ValueError("providers.tts must voice exactly language.allowed")
        if locale := next((locale for locale in self.fixed_texts if locale not in self.language.allowed), None):
            raise ValueError(f"fixed_texts locale {locale} is not allowed")
        if not self.flow.nodes[self.flow.initial_node].pre_identity:
            raise ValueError("the initial node must be pre-identity")
        if self.policies.recording != self.compliance.recording:
            raise ValueError("policies.recording and compliance.recording disagree")
        return self
