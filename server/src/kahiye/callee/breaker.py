from collections import deque
from dataclasses import dataclass, field
from uuid import UUID

FAILURES_TO_OPEN = 5
WINDOW_S = 60.0
OPEN_S = 30.0


@dataclass
class _State:
    failures: deque[float] = field(default_factory=deque)
    opened_at: float | None = None
    trial_at: float | None = None


class Breakers:
    """Per-process circuit breakers, one per lookup integration (Ruling 10)."""

    def __init__(self) -> None:
        self._states: dict[UUID, _State] = {}

    def allow(self, integration_id: UUID, now: float) -> bool:
        state = self._states.get(integration_id)
        if state is None or state.opened_at is None:
            return True
        if now - state.opened_at < OPEN_S:
            return False
        if state.trial_at is not None and now - state.trial_at < OPEN_S:
            return False
        state.trial_at = now
        return True

    def record(self, integration_id: UUID, ok: bool, now: float) -> None:
        if ok:
            self._states.pop(integration_id, None)
            return
        state = self._states.setdefault(integration_id, _State())
        if state.opened_at is not None:
            if state.trial_at is not None:
                state.opened_at, state.trial_at = now, None
            return
        state.failures.append(now)
        while state.failures and now - state.failures[0] >= WINDOW_S:
            state.failures.popleft()
        if len(state.failures) >= FAILURES_TO_OPEN:
            state.failures.clear()
            state.opened_at = now
