from dataclasses import replace
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from kahiye.compliance import A2pFacts, GateInputs, GateResult, a2p_recorded, check_outbound
from kahiye.contracts import HoursWindow

IST = ZoneInfo("Asia/Kolkata")
CALLER = "+919000000001"
EVERY_DAY = HoursWindow(days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start="09:00", end="21:00")
RECORDED = A2pFacts(status="recorded", purposes=("service",), cli_ranges=(CALLER,))
ALLOWED = GateInputs(
    tenant_status="active",
    purpose="service",
    caller_e164=CALLER,
    tenant_dnc=False,
    platform_dnc=False,
    platform_dnc_enabled=True,
    a2p=RECORDED,
    a2p_enforce_from=date(2026, 11, 17),
    windows=(EVERY_DAY,),
    timezone="Asia/Kolkata",
)
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=IST)
LATE = datetime(2026, 11, 20, 22, 0, tzinfo=IST)


def test_allowed_call_has_no_reason_and_no_warnings():
    assert check_outbound(ALLOWED, NOON) == GateResult(outcome="allowed")


@pytest.mark.parametrize("status", ["suspended", "frozen"])
def test_suspended_and_frozen_tenants_are_blocked(status):
    result = check_outbound(replace(ALLOWED, tenant_status=status), NOON)
    assert result == GateResult(outcome="blocked", reason_code="tenant_not_active")


def test_tenant_dnc_blocks():
    assert check_outbound(replace(ALLOWED, tenant_dnc=True), NOON) == GateResult("blocked", "tenant_dnc")


def test_platform_dnc_blocks_only_when_enabled():
    listed = replace(ALLOWED, platform_dnc=True)
    assert check_outbound(listed, NOON) == GateResult("blocked", "platform_dnc")
    assert check_outbound(replace(listed, platform_dnc_enabled=False), NOON) == GateResult("allowed")


def test_undeclared_caller_id_warns_before_the_enforce_date_and_blocks_from_it():
    undeclared = replace(ALLOWED, a2p=None)
    before = check_outbound(undeclared, datetime(2026, 11, 16, 23, 59, tzinfo=IST))
    assert before == GateResult(
        "rescheduled", "outside_calling_window", ("a2p_undeclared",), datetime(2026, 11, 17, 3, 30, tzinfo=UTC)
    )
    assert check_outbound(undeclared, datetime(2026, 11, 16, 12, 0, tzinfo=IST)) == GateResult(
        "allowed", warnings=("a2p_undeclared",)
    )
    assert check_outbound(undeclared, datetime(2026, 11, 17, 0, 0, tzinfo=IST)) == GateResult(
        "blocked", "a2p_undeclared"
    )
    assert check_outbound(undeclared, datetime(2026, 11, 16, 18, 30, tzinfo=UTC)) == GateResult(
        "blocked", "a2p_undeclared"
    )
    assert check_outbound(undeclared, datetime(2026, 11, 16, 18, 29, 59, tzinfo=UTC)).outcome != "blocked"


@pytest.mark.parametrize(
    "a2p",
    [
        replace(RECORDED, status="draft"),
        replace(RECORDED, status="filed"),
        replace(RECORDED, status="rejected"),
        replace(RECORDED, purposes=("transactional",)),
        replace(RECORDED, cli_ranges=("+919000000003",)),
        None,
    ],
)
def test_a2p_declaration_must_be_recorded_for_the_purpose_and_list_the_caller_id(a2p):
    assert a2p_recorded(RECORDED, "service", CALLER)
    assert not a2p_recorded(a2p, "service", CALLER)
    assert check_outbound(replace(ALLOWED, a2p=a2p), NOON) == GateResult("blocked", "a2p_undeclared")


def test_promotional_calls_fail_closed():
    a2p = replace(RECORDED, purposes=("promotional",))
    inputs = replace(ALLOWED, purpose="promotional", a2p=a2p)
    assert check_outbound(inputs, NOON) == GateResult("blocked", "promotional_unconsented")


@pytest.mark.parametrize("windows", [None, ()])
def test_no_calling_policy_blocks(windows):
    assert check_outbound(replace(ALLOWED, windows=windows), NOON) == GateResult("blocked", "no_calling_policy")


def test_outside_the_window_reschedules_to_the_next_start():
    result = check_outbound(ALLOWED, LATE)
    assert result == GateResult(
        "rescheduled", "outside_calling_window", not_before=datetime(2026, 11, 21, 3, 30, tzinfo=UTC)
    )


def test_window_uses_the_tenant_timezone():
    new_york = replace(ALLOWED, timezone="America/New_York")
    assert check_outbound(new_york, NOON).outcome == "rescheduled"
    assert check_outbound(new_york, LATE) == GateResult("allowed")


def test_first_failure_wins_in_spec_order():
    enforced = datetime(2026, 11, 20, 22, 0, tzinfo=IST)
    cases = [
        (replace(ALLOWED, tenant_status="suspended", tenant_dnc=True), "tenant_not_active"),
        (replace(ALLOWED, tenant_dnc=True, platform_dnc=True), "tenant_dnc"),
        (replace(ALLOWED, platform_dnc=True, a2p=None), "platform_dnc"),
        (replace(ALLOWED, a2p=None, purpose="promotional"), "a2p_undeclared"),
        (
            replace(ALLOWED, purpose="promotional", a2p=replace(RECORDED, purposes=("promotional",))),
            "promotional_unconsented",
        ),
        (replace(ALLOWED, windows=None), "no_calling_policy"),
    ]
    for inputs, reason in cases:
        assert check_outbound(inputs, enforced).reason_code == reason
