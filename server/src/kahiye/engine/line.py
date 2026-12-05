from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from kahiye.telephony.base import CarrierCreds
from kahiye.telephony.plivo.adapter import PlivoAdapter

if TYPE_CHECKING:
    from kahiye.engine.deps import EngineDeps
    from kahiye.engine.socket import ClaimedCall


class CallLine(Protocol):
    simulated: bool

    async def hangup(self) -> None: ...

    async def transfer(self, xml_url: str) -> int: ...

    async def stop_stream(self) -> None: ...


@dataclass
class PlivoLine:
    adapter: PlivoAdapter
    creds: CarrierCreds
    carrier_call_id: str
    simulated: bool = field(default=False, init=False)

    async def hangup(self) -> None:
        await self.adapter.hangup(self.creds, self.carrier_call_id)

    async def transfer(self, xml_url: str) -> int:
        return await self.adapter.transfer(self.creds, self.carrier_call_id, xml_url)

    async def stop_stream(self) -> None:
        await self.adapter.stop_stream(self.creds, self.carrier_call_id)


@dataclass
class BrowserLine:
    """A browser test call has no carrier leg: hangups and stream stops are no-ops, transfers are simulated."""

    simulated: bool = field(default=True, init=False)

    async def hangup(self) -> None:
        pass

    async def transfer(self, xml_url: str) -> int:
        raise RuntimeError("a browser call never transfers through a carrier")

    async def stop_stream(self) -> None:
        pass


def line_for(deps: "EngineDeps", call: "ClaimedCall") -> CallLine:
    if call.compiled.call.direction == "web":
        return BrowserLine()
    if call.creds is None or call.carrier_call_id is None:
        raise ValueError(f"phone call {call.call_id} has no carrier leg")
    return PlivoLine(deps.adapter, call.creds, call.carrier_call_id)
