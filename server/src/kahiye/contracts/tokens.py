from typing import Literal
from uuid import UUID

from pydantic import Field

from kahiye.contracts.common import Contract

TokenPurpose = Literal["media", "callback", "test", "play"]
PURPOSE_CODES: dict[TokenPurpose, int] = {"media": 1, "callback": 2, "test": 3, "play": 4}


class CallTokenClaims(Contract):
    call_id: UUID
    tenant_id: UUID
    exp: int = Field(ge=0, lt=2**32)
    kid: int = Field(ge=0, le=255)
    purpose: TokenPurpose
