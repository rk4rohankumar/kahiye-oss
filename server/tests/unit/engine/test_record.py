from structlog.testing import capture_logs

from kahiye.engine.record import BUFFER_LIMIT, CallRecord, EventRow, TurnRow


def test_record_assigns_sequential_seqs():
    record = CallRecord(started=0)
    assert [record.add_turn("user", "user", "haan"), record.add_turn("assistant", "llm", "ji")] == [1, 2]
    reserved = record.next_turn_seq()
    assert record.add_turn("user", "user", "theek hai") == 4
    assert record.add_turn("assistant", "llm", "boliye", interrupted=True, seq=reserved) == 3
    assert [record.add_event("tool_call", {}), record.add_event("error", {})] == [1, 2]
    assert record.next_event_seq() == 3
    assert [turn.seq for turn in record.turns] == [1, 2, 4, 3]
    assert record.turns[3] == TurnRow(3, "assistant", "llm", "boliye", interrupted=True)
    assert record.events == [EventRow(1, "tool_call", {}), EventRow(2, "error", {})]


def test_record_event_seqs_continue_after_earlier_writers():
    record = CallRecord(started=0, event_seq=3)
    assert record.add_event("disclosure_played", {}) == 4
    assert record.next_event_seq() == 5
    assert record.add_turn("user", "user", "haan") == 1


def test_record_drops_oldest_events_but_never_turns_over_the_limit():
    assert BUFFER_LIMIT == 2000
    record = CallRecord(started=0, limit=4)
    with capture_logs() as logs:
        for n in range(3):
            record.add_event(f"e{n}", {})
        record.add_turn("user", "user", "t1")
        record.add_turn("user", "user", "t2")
        for n in range(3, 6):
            record.add_turn("user", "user", f"t{n}")
    assert [event.type for event in record.events] == []
    assert [turn.spoken_text for turn in record.turns] == ["t1", "t2", "t3", "t4", "t5"]
    assert record.dropped == 3
    assert logs == [{"event": "call_record_overflow", "limit": 4, "log_level": "error"}]


def test_record_requeue_keeps_order():
    record = CallRecord(started=0)
    record.add_turn("user", "user", "t1")
    record.add_event("e1", {})
    turns, events = record.drain()
    assert (record.turns, record.events) == ([], [])
    record.add_turn("assistant", "llm", "t2")
    record.add_event("e2", {})
    record.requeue(turns, events)
    assert [turn.spoken_text for turn in record.turns] == ["t1", "t2"]
    assert [event.type for event in record.events] == ["e1", "e2"]


def test_reserved_events_take_a_seq_without_buffering():
    record = CallRecord(started=0, event_seq=4)
    record.add_event("node_enter", {"node": "main"})
    row = record.reserve_event("escalation", {"source": "phrase"})
    record.add_event("transfer", {"outcome": "connected"})
    assert (row.seq, row.type) == (6, "escalation")
    assert [(event.seq, event.type) for event in record.events] == [(5, "node_enter"), (7, "transfer")]
