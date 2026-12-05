import time
from dataclasses import dataclass
from typing import Any, Literal

import structlog

BUFFER_LIMIT = 2000
logger = structlog.get_logger()


@dataclass
class TurnRow:
    seq: int
    role: Literal["user", "assistant"]
    source: Literal["llm", "system", "user"]
    spoken_text: str
    interrupted: bool = False
    t_start_ms: int | None = None
    t_end_ms: int | None = None
    node: str | None = None
    language: str | None = None
    latency_ms: int | None = None


@dataclass
class EventRow:
    seq: int
    type: str
    payload: dict[str, Any]


class CallRecord:
    def __init__(self, *, started: float, limit: int = BUFFER_LIMIT, event_seq: int = 0):
        self.started = started
        self.limit = limit
        self.turns: list[TurnRow] = []
        self.events: list[EventRow] = []
        self.dropped = 0
        self._turn_seq = 0
        self._event_seq = event_seq

    def elapsed_ms(self) -> int:
        return round((time.monotonic() - self.started) * 1000)

    def add_turn(
        self,
        role: Literal["user", "assistant"],
        source: Literal["llm", "system", "user"],
        spoken_text: str,
        *,
        interrupted: bool = False,
        t_start_ms: int | None = None,
        t_end_ms: int | None = None,
        node: str | None = None,
        language: str | None = None,
        latency_ms: int | None = None,
        seq: int | None = None,
    ) -> int:
        row = TurnRow(
            seq or self.next_turn_seq(),
            role,
            source,
            spoken_text,
            interrupted,
            t_start_ms,
            t_end_ms,
            node,
            language,
            latency_ms,
        )
        self.turns.append(row)
        self._trim()
        return row.seq

    def next_turn_seq(self) -> int:
        self._turn_seq += 1
        return self._turn_seq

    def add_event(self, type: str, payload: dict[str, Any]) -> int:
        self.events.append(EventRow(self.next_event_seq(), type, payload))
        self._trim()
        return self._event_seq

    def reserve_event(self, type: str, payload: dict[str, Any]) -> EventRow:
        return EventRow(self.next_event_seq(), type, payload)

    def next_event_seq(self) -> int:
        self._event_seq += 1
        return self._event_seq

    def drain(self) -> tuple[list[TurnRow], list[EventRow]]:
        turns, events = self.turns, self.events
        self.turns, self.events = [], []
        return turns, events

    def requeue(self, turns: list[TurnRow], events: list[EventRow]) -> None:
        self.turns[:0] = turns
        self.events[:0] = events
        self._trim()

    def _trim(self) -> None:
        over = min(len(self.turns) + len(self.events) - self.limit, len(self.events))
        if over <= 0:
            return
        if not self.dropped:
            logger.error("call_record_overflow", limit=self.limit)
        del self.events[:over]
        self.dropped += over
