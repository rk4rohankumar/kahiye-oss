from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from kahiye.compliance.windows import in_window, next_window_start
from kahiye.contracts import HoursWindow, Purpose

GateReason = Literal[
    "tenant_not_active",
    "tenant_dnc",
    "platform_dnc",
    "a2p_undeclared",
    "promotional_unconsented",
    "no_calling_policy",
    "outside_calling_window",
    "no_engine_slot",
]
A2P_ZONE = ZoneInfo("Asia/Kolkata")
NO_SLOT_DELAY = timedelta(seconds=30)


@dataclass(frozen=True)
class A2pFacts:
    status: str
    purposes: tuple[str, ...]
    cli_ranges: tuple[str, ...]


@dataclass(frozen=True)
class GateInputs:
    tenant_status: str
    purpose: Purpose
    caller_e164: str
    tenant_dnc: bool
    platform_dnc: bool
    platform_dnc_enabled: bool
    a2p: A2pFacts | None
    a2p_enforce_from: date
    windows: tuple[HoursWindow, ...] | None
    timezone: str


@dataclass(frozen=True)
class GateResult:
    outcome: Literal["allowed", "blocked", "rescheduled"]
    reason_code: GateReason | None = None
    warnings: tuple[str, ...] = ()
    not_before: datetime | None = None


def a2p_recorded(a2p: A2pFacts | None, purpose: Purpose, caller_e164: str) -> bool:
    return a2p is not None and a2p.status == "recorded" and purpose in a2p.purposes and caller_e164 in a2p.cli_ranges


def check_outbound(inputs: GateInputs, now: datetime) -> GateResult:
    if inputs.tenant_status != "active":
        return GateResult("blocked", "tenant_not_active")
    if inputs.tenant_dnc:
        return GateResult("blocked", "tenant_dnc")
    if inputs.platform_dnc_enabled and inputs.platform_dnc:
        return GateResult("blocked", "platform_dnc")
    warnings: tuple[str, ...] = ()
    if not a2p_recorded(inputs.a2p, inputs.purpose, inputs.caller_e164):
        if now.astimezone(A2P_ZONE).date() >= inputs.a2p_enforce_from:
            return GateResult("blocked", "a2p_undeclared")
        warnings = ("a2p_undeclared",)
    if inputs.purpose == "promotional":
        return GateResult("blocked", "promotional_unconsented")
    if not inputs.windows:
        return GateResult("blocked", "no_calling_policy")
    zone = ZoneInfo(inputs.timezone)
    if not in_window(inputs.windows, zone, now):
        return GateResult(
            "rescheduled", "outside_calling_window", warnings, next_window_start(inputs.windows, zone, now)
        )
    return GateResult("allowed", warnings=warnings)
