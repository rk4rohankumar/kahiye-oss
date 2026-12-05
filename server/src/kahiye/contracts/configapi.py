from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError

from kahiye.contracts.callsetup import CalleeContext, RoutingDecision
from kahiye.contracts.common import E164, Contract, Identifier, Locale
from kahiye.contracts.compiled import CompiledCall
from kahiye.contracts.persona import Voice


class ConfigCreate(Contract):
    slug: Identifier
    name: str = Field(min_length=1)
    config: dict[str, Any]


class DraftPut(Contract):
    config: dict[str, Any]


class ConfigResource(Contract):
    id: UUID
    slug: str
    name: str
    revision: int
    draft_config: dict[str, Any]
    current_version_id: UUID | None
    current_version_no: int | None


class PublishResult(Contract):
    version_id: UUID
    version_no: int
    config_hash: str
    warnings: list[str]


class VersionSummary(Contract):
    id: UUID
    version_no: int
    config_hash: str
    published_at: AwareDatetime
    published_by_email: str | None


class VersionDetail(VersionSummary):
    config: dict[str, Any]


class RollbackBody(Contract):
    version_id: UUID


class PreviewRequest(Contract):
    direction: Literal["inbound", "outbound"]
    phone_number_id: UUID | None = None
    from_e164: E164 | None = None
    to_e164: E164 | None = None
    agent: Identifier | None = None
    persona: Identifier | None = None
    draft: bool = False
    variables: dict[str, str | int | float | bool] = {}
    callee: CalleeContext | None = None
    live_lookup: bool = False
    at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _draft_names_agent(self) -> Self:
        if self.draft and self.agent is None:
            detail = InitErrorDetails(
                type=PydanticCustomError("draft_needs_agent", "a draft preview needs an agent"),
                loc=("agent",),
                input=None,
            )
            raise ValidationError.from_exception_data("PreviewRequest", [detail])
        return self


class PreviewResponse(Contract):
    routing_trace: RoutingDecision
    compiled: CompiledCall
    config_hash: str
    warnings: list[str]


class AudioReadiness(Contract):
    persona_version_id: UUID
    persona_slug: str
    locale: Locale
    ready: int
    pending: int
    failed: int
    missing: int


class VoiceOption(Contract):
    speaker: str
    label: str
    gender: Literal["female", "male"]
    locales: list[Locale]


class VoiceSample(Contract):
    locale: Locale
    voice: Voice
    text: str = Field(min_length=1, max_length=200)
