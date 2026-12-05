from typing import Literal

from pydantic import ConfigDict, Field

from kahiye.contracts.common import Contract

ID_MAX = 128


class WebRTCOffer(Contract):
    model_config = ConfigDict(extra="ignore")

    sdp: str = Field(max_length=20_000)
    type: Literal["offer"]
    pc_id: str | None = Field(default=None, max_length=ID_MAX)
    restart_pc: bool | None = None


class IceCandidateIn(Contract):
    model_config = ConfigDict(extra="ignore")

    candidate: str = Field(max_length=1_000)
    sdp_mid: str | None = Field(default=None, max_length=ID_MAX)
    sdp_mline_index: int | None = None


class IcePatch(Contract):
    model_config = ConfigDict(extra="ignore")

    pc_id: str = Field(max_length=ID_MAX)
    candidates: list[IceCandidateIn] = Field(max_length=50)
