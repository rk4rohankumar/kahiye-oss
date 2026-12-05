from typing import Annotated, Any, TypedDict
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, TypeAdapter, field_validator
from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError

from kahiye.contracts.common import E164, Contract
from kahiye.contracts.faults import Faults
from kahiye.contracts.turn_profile import TurnProfile

FAULTS_KEY = "_faults"
OVERRIDE_KEY = "_turn_profile_override"
RESERVED_KEYS = (FAULTS_KEY, OVERRIDE_KEY)


class Reserved(TypedDict, total=False):
    _faults: Faults
    _turn_profile_override: TurnProfile


RESERVED = TypeAdapter(Reserved)


class CallContact(Contract):
    external_id: str | None = Field(default=None, min_length=1, max_length=255)


class CallCreate(Contract):
    to: E164
    from_number_id: UUID | None = None
    agent: str | None = None
    persona: str | None = None
    contact: CallContact = CallContact()
    variables: dict[str, Any] = Field(default={}, max_length=50)
    not_before: AwareDatetime | None = None

    @field_validator("variables")
    @classmethod
    def _flat_and_unreserved(cls, variables: dict[str, Any]) -> dict[str, Any]:
        RESERVED.validate_python({key: variables[key] for key in RESERVED_KEYS if key in variables})
        for key, value in variables.items():
            if key in RESERVED_KEYS:
                continue
            if key.startswith("_"):
                raise ValueError(f"variable {key} is reserved: names starting with _ are not allowed")
            if not isinstance(value, str | int | float | bool):
                raise ValueError(f"variable {key} must be a string, number or boolean")
        return variables


class CallAccepted(Contract):
    id: UUID
    status: str
    not_before: AwareDatetime


VariableKey = Annotated[str, StringConstraints(max_length=64)]
VariableValue = Annotated[str, StringConstraints(max_length=1000)] | int | float | bool


class TestCallCreate(Contract):
    __test__ = False

    agent_id: UUID
    draft: bool = True
    persona_id: UUID | None = None
    variables: dict[VariableKey, VariableValue] = Field(default={}, max_length=50)
    narrowband: bool = True
    faults: Faults | None = None

    @field_validator("variables")
    @classmethod
    def _unreserved(cls, variables: dict[str, VariableValue]) -> dict[str, VariableValue]:
        for key in variables:
            if key.startswith("_"):
                detail = InitErrorDetails(
                    type=PydanticCustomError(
                        "reserved_variable",
                        "variable {key} is reserved: names starting with _ are not allowed",
                        {"key": key},
                    ),
                    loc=(key,),
                    input=variables[key],
                )
                raise ValidationError.from_exception_data("TestCallCreate", [detail])
        return variables


class TestCallStarted(Contract):
    __test__ = False

    call_id: UUID
    offer_url: str
    expires_at: AwareDatetime
