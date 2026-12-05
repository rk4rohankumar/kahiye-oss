from typing import Self

from pydantic import Field, model_validator

from kahiye.contracts.common import BuiltinToolName, Contract


class Faults(Contract):
    drop_tool_calls: list[BuiltinToolName] | None = None
    stt_fail_after_s: float | None = Field(default=None, gt=0)
    llm_ttft_delay_s: float | None = Field(default=None, gt=0)
    lookup_hang: bool | None = None
    engine_exit_after_s: float | None = Field(default=None, gt=0)
    engine_exit_before_media: bool | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not any(getattr(self, name) for name in type(self).model_fields):
            raise ValueError("faults must inject at least one fault")
        return self
