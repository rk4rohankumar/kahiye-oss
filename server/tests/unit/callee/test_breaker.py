from uuid import UUID

from kahiye.callee.breaker import Breakers

A, B = UUID(int=1), UUID(int=2)


def fail(breakers: Breakers, at: float, integration: UUID = A) -> None:
    assert breakers.allow(integration, at)
    breakers.record(integration, False, at)


def test_five_failures_in_sixty_seconds_open_for_thirty():
    breakers = Breakers()
    for at in (0.0, 10.0, 20.0, 30.0):
        fail(breakers, at)
    assert breakers.allow(A, 59.0)
    breakers.record(A, False, 59.0)
    assert not breakers.allow(A, 59.0)
    assert not breakers.allow(A, 88.9)
    assert breakers.allow(B, 60.0)
    assert breakers.allow(A, 89.0)


def test_failures_spread_over_sixty_one_seconds_stay_closed():
    breakers = Breakers()
    for at in (0.0, 15.25, 30.5, 45.75, 61.0):
        fail(breakers, at)
    assert breakers.allow(A, 61.0)


def test_half_open_success_closes():
    breakers = Breakers()
    for at in range(5):
        fail(breakers, float(at))
    assert breakers.allow(A, 34.0)
    assert not breakers.allow(A, 34.5)
    breakers.record(A, True, 35.0)
    assert breakers.allow(A, 35.0) and breakers.allow(A, 35.1)
    for at in (36.0, 37.0, 38.0, 39.0):
        fail(breakers, at)
    assert breakers.allow(A, 39.5)


def test_half_open_failure_reopens_for_thirty():
    breakers = Breakers()
    for at in range(5):
        fail(breakers, float(at))
    fail(breakers, 34.0)
    assert not breakers.allow(A, 63.9)
    assert breakers.allow(A, 64.0)


def test_a_trial_that_never_reports_is_retried_after_thirty():
    breakers = Breakers()
    for at in range(5):
        fail(breakers, float(at))
    assert breakers.allow(A, 34.0)
    assert not breakers.allow(A, 63.9)
    assert breakers.allow(A, 64.0)
