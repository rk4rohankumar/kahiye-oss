from collections import Counter
from collections.abc import Iterable
from functools import cache
from typing import Annotated, Final, Literal, Self
from zoneinfo import available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_by_name=True, serialize_by_alias=True, allow_inf_nan=False)


def omit_none(value: object) -> bool:
    return value is None


def omit_false(value: object) -> bool:
    return value is False


def omit_true(value: object) -> bool:
    return value is True


def omit_empty(value: object) -> bool:
    return not value


@cache
def zone_names() -> frozenset[str]:
    """IANA zone names, exact case; Factory is a tzdata placeholder, not a place."""
    return frozenset(available_timezones() - {"Factory"})


def known_zone(name: str) -> str:
    if name not in zone_names():
        raise ValueError(f"unknown timezone {name!r}")
    return name


Locale = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}-[A-Z]{2}$")]
E164 = Annotated[str, StringConstraints(pattern=r"^\+[1-9]\d{7,14}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=48)]
Timezone = Annotated[str, StringConstraints(min_length=1, max_length=64), AfterValidator(known_zone)]
HHMM = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Direction = Literal["inbound", "outbound", "web"]
Purpose = Literal["service", "transactional", "promotional", "government"]
FixedTextKey = Literal[
    "disclosure",
    "greeting",
    "silence_probe",
    "tool_wait_filler",
    "ttft_filler",
    "farewell",
    "wrap_up",
    "voicemail",
    "apology",
    "closing",
    "transfer_line",
    "escalation_handoff",
    "escalation_alerted",
    "recording_stopped",
    "opt_out_confirmation",
    "take_message_prompt",
]
BuiltinToolName = Literal[
    "end_call",
    "transfer_to_human",
    "switch_language",
    "schedule_callback",
    "send_link",
    "save_answers",
    "opt_out",
    "escalate",
    "decline_recording",
]
StepTool = Literal["transfer_to_human", "switch_language", "schedule_callback", "send_link"]
HAIKU: Final = "claude-haiku-4-5"
SONNET: Final = "claude-sonnet-5"
LlmModel = Literal["claude-haiku-4-5", "claude-sonnet-5"]


def first_duplicate(values: Iterable[str]) -> str | None:
    return next((value for value, count in Counter(values).items() if count > 1), None)


def require_unique(values: Iterable[str], what: str) -> None:
    if duplicates := sorted(value for value, count in Counter(values).items() if count > 1):
        raise ValueError(f"duplicate {what}: {', '.join(duplicates)}")


class TurnProfileRef(Contract):
    name: Identifier
    version: int = Field(ge=1)


class HoursWindow(Contract):
    days: list[Weekday] = Field(min_length=1)
    start: HHMM
    end: HHMM

    @model_validator(mode="after")
    def _check(self) -> Self:
        require_unique(self.days, "days")
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self
