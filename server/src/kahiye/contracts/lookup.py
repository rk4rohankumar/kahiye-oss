from typing import Any, Final, Literal, Self, get_args
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from kahiye.contracts.calls import VariableKey
from kahiye.contracts.common import E164, Contract, Direction, Identifier, Locale, Timezone

LookupVersion = Literal["2026-10-01"]
LOOKUP_VERSION: Final[LookupVersion] = get_args(LookupVersion)[0]


class LookupCampaign(Contract):
    id: UUID
    name: str


class LookupCall(Contract):
    id: UUID
    direction: Direction
    from_: E164 | None = Field(alias="from")
    to: E164 | None
    number_id: UUID | None
    campaign: LookupCampaign | None = None
    is_test: bool


class LookupContactRef(Contract):
    phone: E164
    external_id: str | None
    contact_id: UUID | None


class LookupRequest(Contract):
    version: LookupVersion
    request_id: str
    call: LookupCall
    contact: LookupContactRef


class LookupContact(Contract):
    model_config = ConfigDict(extra="ignore")

    external_id: str | None = Field(default=None, max_length=255)
    name: str | None = Field(default=None, max_length=200)
    first_name: str | None = Field(default=None, max_length=100)
    language: Locale | None = None
    timezone: Timezone | None = None
    attributes: dict[str, Any] = {}

    @model_validator(mode="after")
    def _first_name(self) -> Self:
        if self.first_name is None and self.name and (tokens := self.name.split()):
            self.first_name = tokens[0][:100]
        return self


class LookupRouting(Contract):
    model_config = ConfigDict(extra="ignore")

    agent: Identifier | None = None
    persona: Identifier | None = None


class LookupResponse(Contract):
    model_config = ConfigDict(extra="ignore")

    found: bool = False
    contact: LookupContact | None = None
    candidates: list[LookupContact] | None = Field(default=None, max_length=3)
    routing: LookupRouting | None = None
    variables: dict[VariableKey, str | int | float | bool] = Field(default={}, max_length=50)
