from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from kahiye.contracts import hashing
from kahiye.contracts.common import E164, Contract, Direction, Locale, Purpose, Timezone, omit_empty, omit_none
from kahiye.contracts.compiled import CompiledCall
from kahiye.contracts.faults import Faults
from kahiye.contracts.turn_profile import TurnProfile

LookupOutcome = Literal["matched", "ambiguous", "unmatched", "timeout", "error", "circuit_open", "not_configured"]


class CallRequest(Contract):
    source: Literal["api", "campaign", "callback", "test_call"]
    agent: str | None = None
    persona: str | None = None
    contact_external_id: str | None = None
    variables: dict[str, Any] = {}
    faults: Faults | None = Field(default=None, exclude_if=omit_none)
    turn_profile_override: TurnProfile | None = Field(default=None, exclude_if=omit_none)
    narrowband: bool | None = Field(default=None, exclude_if=omit_none)


class CalleeCandidate(Contract):
    contact_id: UUID | None
    external_id: str | None = None
    name: str | None = None
    first_name: str | None = None
    language: Locale | None = None
    attributes: dict[str, Any] = {}


class CalleeContext(Contract):
    source: Literal["upload", "lookup", "both", "none"] = "none"
    lookup_outcome: LookupOutcome = "not_configured"
    ambiguous: bool = False
    contact_id: UUID | None = None
    phone: E164 | None = None
    external_id: str | None = None
    name: str | None = None
    first_name: str | None = None
    timezone: Timezone | None = None
    language: Locale | None = None
    attributes: dict[str, Any] = {}
    variables: dict[str, str | int | float | bool] = {}
    candidates: list[CalleeCandidate] = Field(default=[], max_length=3)


class CallSetupInputs(Contract):
    tenant_id: UUID
    direction: Direction
    phone_number_id: UUID | None = None
    from_e164: E164 | None = None
    to_e164: E164 | None = None
    carrier_call_id: str | None = None
    call_id: UUID
    request: CallRequest | None = None
    is_test: bool = False
    agent_draft_revision: int | None = None
    callee_fixture: CalleeContext | None = Field(default=None, exclude_if=omit_none)
    now: AwareDatetime
    lookup_budget_ms: int = Field(gt=0)
    retries: int = Field(ge=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        phone_missing = self.direction != "web" and None in (self.phone_number_id, self.to_e164)
        if phone_missing or (self.direction == "outbound" and self.from_e164 is None):
            raise ValueError(
                "phone_number_id and to_e164 are required unless direction is web; from_e164 is required for outbound"
            )
        return self


class LookupTrace(Contract):
    outcome: LookupOutcome
    http_status: int | None = None
    latency_ms: int | None = None
    attempt: int | None = None
    dropped_attributes: list[str] = []


class OverrideTrace(Contract):
    requested: dict[str, str]
    applied: bool
    rejected_reason: str | None = None


class RuleTrace(Contract):
    rule_id: str
    matched: bool
    first_failed_leaf: str | None = None


class Chosen(Contract):
    source: Literal[
        "request", "campaign_fixed", "lookup_override", "rule", "number_default", "campaign_routed", "tenant_default"
    ]
    rank: int = Field(ge=1, le=5)
    agent_version_id: UUID | None = None
    persona_version_id: UUID | None = None
    language: Locale


class CandidateRoute(Contract):
    contact_id: UUID | None
    agent_version_id: UUID | None
    rule_id: str | None


class RoutingDecision(Contract):
    ruleset_version: int | None = None
    inputs_digest: str
    inputs_preview: dict[str, Any] = {}
    lookup: LookupTrace | None = None
    override: OverrideTrace | None = None
    rules: list[RuleTrace] = []
    chosen: Chosen
    warnings: list[str] = []
    candidates: list[CandidateRoute] = Field(default=[], exclude_if=omit_empty)


class ComplianceSnapshot(Contract):
    purpose: Purpose
    recording: bool
    disclosure_template_version: str
    outcome: Literal["allowed", "blocked", "rescheduled"] = "allowed"
    reason_code: str | None = None
    warnings: list[str] = []


class PreparedCall(Contract):
    callee: CalleeContext
    decision: RoutingDecision
    compliance: ComplianceSnapshot
    compiled: CompiledCall
    config_hash: str

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.config_hash != hashing.config_hash(self.compiled):
            raise ValueError("config_hash does not match compiled")
        return self
