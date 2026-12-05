import re
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from kahiye.contracts.common import E164, Contract, Identifier, Locale, Timezone, require_unique

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
VALUE_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

AttributeType = Literal["string", "number", "boolean", "enum", "date"]


class ContactAttributeDef(Contract):
    key: Identifier
    type: AttributeType
    enum_values: list[str] | None = None
    label: str = Field(min_length=1, max_length=80)
    prompt_visible: bool = False
    sensitive: bool = False
    pii: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.type == "enum":
            if not self.enum_values or len(self.enum_values) > 50:
                raise ValueError("enum attributes need 1-50 enum_values")
            require_unique(self.enum_values, "enum_values")
        elif self.enum_values is not None:
            raise ValueError("only enum attributes take enum_values")
        return self


class ContactUpsert(Contract):
    phone: str = Field(min_length=1, max_length=32)
    external_id: str | None = Field(default=None, min_length=1, max_length=255)
    name: str | None = Field(default=None, max_length=200)
    language: Locale | None = None
    timezone: Timezone | None = None
    attributes: dict[str, Any] = {}

    @field_validator("phone", "external_id", "name")
    @classmethod
    def _no_controls(cls, value: str | None) -> str | None:
        if value is not None and CONTROL_CHARS.search(value):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("attributes")
    @classmethod
    def _no_control_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if CONTROL_CHARS.search(key) or (isinstance(item, str) and VALUE_CONTROL_CHARS.search(item)):
                raise ValueError(f"{key!r} must not contain control characters")
        return value


class ContactView(Contract):
    id: UUID
    phone_e164: E164
    external_id: str | None
    name: str | None
    language: str | None
    timezone: str | None
    attributes: dict[str, Any]
    source: Literal["csv", "api", "lookup", "unknown"]
    calls_count: int
    last_called_at: AwareDatetime | None
    last_outcome: str | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ContactPage(Contract):
    items: list[ContactView]
    next_cursor: str | None


class BulkUpsert(Contract):
    contacts: list[ContactUpsert] = Field(min_length=1, max_length=500)


class RowIssue(Contract):
    row: int
    code: str
    message: str
    field: str | None = None


class ImportReport(Contract):
    inserted: int
    updated: int
    adopted: int
    merged: int
    rejected: int
    issues: list[RowIssue]
    ignored_columns: list[str]
