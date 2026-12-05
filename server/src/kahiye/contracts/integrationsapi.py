import re
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from kahiye.contracts.common import Contract

HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
RESERVED_HEADERS = frozenset({"host", "content-type", "content-length"})
AuthToken = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f\x7f]*$")]


class LookupAuthIn(Contract):
    type: Literal["none", "bearer", "header"]
    header_name: str | None = None
    token: AuthToken | None = Field(default=None, repr=False)

    @field_validator("header_name")
    @classmethod
    def _header_name(cls, name: str | None) -> str | None:
        if name is None:
            return name
        if not HEADER_NAME.match(name):
            raise ValueError("header_name must be 1-64 letters, digits or hyphens")
        if name.lower() in RESERVED_HEADERS or name.lower().startswith("x-kahiye-"):
            raise PydanticCustomError("reserved_header", "header {name} is reserved", {"name": name})
        return name

    @model_validator(mode="after")
    def _check(self) -> Self:
        # bearer/header without a token keep the stored one; put_lookup refuses that when none is stored
        if self.type == "none" and self.token is not None:
            raise ValueError("none auth takes no token")
        if (self.type == "header") != (self.header_name is not None):
            raise ValueError("header_name is required for header auth and only allowed there")
        return self


class LookupIntegrationPut(Contract):
    url: str = Field(max_length=2048)
    auth: LookupAuthIn = Field(default_factory=lambda: LookupAuthIn(type="none"))

    @field_validator("url")
    @classmethod
    def _https(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or any(c.isspace() for c in url):
            raise ValueError("url must be an https URL with a host")
        return url


class LookupIntegrationView(Contract):
    id: UUID
    url: str
    auth_type: Literal["none", "bearer", "header"]
    header_name: str | None
    enabled: bool
    conformance_passed_at: AwareDatetime | None
    signing_secret: str | None = None


class ConformanceCase(Contract):
    name: str
    passed: bool
    detail: str


class ConformanceReport(Contract):
    passed: bool
    cases: list[ConformanceCase]
    checked_at: AwareDatetime
