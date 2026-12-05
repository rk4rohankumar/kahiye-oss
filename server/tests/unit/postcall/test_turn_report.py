import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from kahiye.postcall.turn_report import (
    REVIEW_COLUMNS,
    CallRow,
    EventView,
    TurnRowView,
    build_report,
    read_review,
    render_markdown,
)

REPO = Path(__file__).parents[4]
HASH_C = "sha256:" + "c" * 64
HASH_B = "sha256:" + "b" * 64
HASH_X = "sha256:" + "e" * 64


def turn(
    seq: int, role: str, text: str, start: int, end: int, *, interrupted: bool = False, source: str = ""
) -> TurnRowView:
    return TurnRowView(seq, role, source or ("llm" if role == "assistant" else "user"), text, interrupted, start, end)


def timing(
    latency_ms: int, ended_by: str = "ExternalUserTurnStopStrategy", final_ms: int | None = 200, fallback: bool = False
) -> EventView:
    payload = {"latency_ms": latency_ms, "ended_by": ended_by, "speech_end_to_final_ms": final_ms, "fallback": fallback}
    return EventView(0, "turn_timing", payload)


def row(
    *,
    name: str = "pstn_c",
    version: int = 1,
    hash: str = HASH_C,
    faulted: bool = False,
    is_test: bool = False,
    latency: dict[str, Any] | None = None,
    turns: list[TurnRowView] | None = None,
    events: list[EventView] | None = None,
    call_id: UUID | None = None,
) -> CallRow:
    return CallRow(
        call_id or uuid4(),
        name,
        version,
        hash,
        faulted,
        is_test,
        {"media_in_per_s_p5": 50} if latency is None else latency,
        turns or [],
        events or [],
    )


def test_calls_group_by_snapshot_hash_name_and_version():
    rows = [
        row(),
        row(),
        row(name="pstn_c+override", hash=HASH_X),
        row(name="pstn_b", hash=HASH_B),
        row(version=2),
    ]
    report = build_report(rows, {}, None)
    assert [(group.name, group.version, group.hash, group.calls) for group in report.groups] == [
        ("pstn_b", 1, HASH_B, 1),
        ("pstn_c", 1, HASH_C, 2),
        ("pstn_c", 2, HASH_C, 1),
        ("pstn_c+override", 1, HASH_X, 1),
    ]


def test_faults_test_calls_and_low_media_rate_calls_are_excluded_and_counted():
    rows = [
        row(faulted=True, is_test=True),
        row(is_test=True),
        row(events=[EventView(3, "media_rate_low", {"at_s": 4, "count": 19})]),
        row(latency={"media_in_per_s_p5": 30}),
        row(latency={}),
        row(),
    ]
    report = build_report(rows, {}, None)
    assert report.excluded == {"faults": 1, "test": 1, "low_media_rate": 2}
    assert [group.calls for group in report.groups] == [2]


def test_pooled_turn_percentiles_use_turn_timing_events():
    rows = [
        row(latency={"media_in_per_s_p5": 50, "turn_p95": 1}, events=[timing(1000), timing(2000)]),
        row(events=[timing(3000), timing(6000)]),
    ]
    [group] = build_report(rows, {}, None).groups
    assert (group.values["turn_p50"], group.values["turn_p95"]) == (2000, 6000)


def test_stop_timeout_turns_are_reported_separately():
    events = [timing(900), timing(1100), timing(5400, "stop_timeout", None), timing(4000, fallback=True)]
    [group] = build_report([row(events=events)], {}, None).groups
    assert (group.values["turn_p50"], group.values["turn_p95"]) == (1100, 5400)
    assert (group.values["clean_turn_p50"], group.values["clean_turn_p95"]) == (900, 1100)
    assert group.values["stop_timeout_share"] == 0.25
    assert (group.values["speech_end_to_final_p50"], group.values["speech_end_to_final_p95"]) == (200, 200)


def test_per_call_component_latencies_are_pooled():
    rows = [
        row(latency={"media_in_per_s_p5": 50, "llm_ttft_p50": 400, "llm_ttft_p95": 900, "ttfa_ms": 1500}),
        row(latency={"media_in_per_s_p5": 50, "llm_ttft_p50": 600, "llm_ttft_p95": 2000, "ttfa_ms": 900}),
    ]
    [group] = build_report(rows, {}, None).groups
    assert (group.values["llm_ttft_p50"], group.values["llm_ttft_p95"]) == (400, 2000)
    assert (group.values["ttfa_p50"], group.values["ttfa_p95"]) == (900, 1500)
    assert group.values["stt_final_p50"] is None


def test_false_interruption_and_missed_barge_in_candidates_from_rows():
    turns = [
        turn(1, "assistant", "pehli baat", 1000, 2000, interrupted=True),
        turn(2, "user", "haan", 1900, 2400),
        turn(3, "assistant", "doosri baat", 3000, 4000, interrupted=True),
        turn(4, "user", "ruko ruko ek minat", 3900, 4800),
        turn(5, "assistant", "teesri baat yeh hai", 5000, 9000),
        turn(6, "user", "mujhe kuch poochhna hai", 6000, 7000),
        turn(7, "user", "haan", 7500, 8000),
        turn(8, "assistant", "chauthi baat", 10000, 11000, interrupted=True),
        turn(9, "user", "Haan, ji।", 10900, 11500),
        turn(10, "user", "", 11600, 11800),
        turn(11, "assistant", "paanchvi baat", 12000, 13000, interrupted=True),
    ]
    latency = {"media_in_per_s_p5": 50, "interruptions": 4}
    [group] = build_report([row(latency=latency, turns=turns)], {}, None).groups
    assert group.bot_turns == 5
    assert group.values["interruptions_per_100"] == 80.0
    assert group.values["false_interruption_candidates_per_100"] == 60.0
    assert group.values["missed_barge_in_candidates_per_100"] == 20.0
    assert group.values["truncated_candidates_per_100"] == 40.0


def test_review_counts_merge_per_100_bot_turns(tmp_path):
    first, second, unreviewed = uuid4(), uuid4(), uuid4()
    bot = [turn(n, "assistant", "ji", n * 1000, n * 1000 + 500) for n in range(1, 6)]
    path = tmp_path / "review.csv"
    path.write_text(
        ",".join(REVIEW_COLUMNS)
        + f"\n{first},jio-android-quiet,jio,android,quiet,no,1,0,2,0,"
        + f"\n{second},airtel-feature-street,airtel,feature,street,yes,0,1,0,1,clipped once\n"
    )
    review = read_review(path)
    assert review[second].echo_case and not review[first].echo_case
    rows = [row(call_id=first, turns=bot), row(call_id=second, turns=bot[:3]), row(call_id=unreviewed, turns=bot)]
    [group] = build_report(rows, review, None).groups
    assert (group.calls, group.reviewed, group.bot_turns) == (3, 2, 13)
    assert group.values["false_interruptions_per_100"] == 12.5
    assert group.values["missed_barge_ins_per_100"] == 12.5
    assert group.values["truncated_short_replies_per_100"] == 25.0
    assert group.values["abandoned_turns_per_100"] == 12.5


def test_echo_case_reports_false_interruptions_and_echo_transcripts(tmp_path):
    echo, other = uuid4(), uuid4()
    turns = [
        turn(1, "assistant", "yeh call record ho rahi hai", 0, 6000, source="system"),
        turn(2, "user", "hello", 3000, 3500),
        turn(3, "assistant", "aapka order kal aayega", 8000, 11000),
        turn(4, "user", "order kal aayega", 11200, 12000),
        turn(5, "assistant", "aur kuch", 13000, 14000, interrupted=True),
        turn(6, "user", "haan", 13900, 14200),
        turn(7, "assistant", "dhanyavaad", 20000, 21000),
        turn(8, "user", "dhanyavaad", 23000, 23500),
    ]
    path = tmp_path / "review.csv"
    path.write_text(",".join(REVIEW_COLUMNS) + f"\n{echo},jio-android-speaker,jio,android,speaker,yes,2,0,0,0,\n")
    [group] = build_report(
        [row(call_id=echo, turns=turns), row(call_id=other, turns=turns)], read_review(path), None
    ).groups
    assert group.echo == {
        "calls": 1,
        "bot_turns": 3,
        "false_interruption_candidates": 1,
        "false_interruptions_reviewed": 2,
        "echo_transcripts": 1,
        "disclosure_talk_overs": 1,
    }
    assert build_report([row(turns=turns)], {}, None).groups[0].echo is None


def test_wer_is_reported_when_a_reference_exists(tmp_path):
    with_ref, without_ref = uuid4(), uuid4()
    (tmp_path / f"{with_ref}.txt").write_text("haan ji theek hai\n")
    turns = [
        turn(1, "user", "haan ji", 0, 500),
        turn(2, "assistant", "ji", 600, 900),
        turn(3, "user", "theek", 1000, 1300),
    ]
    [group] = build_report(
        [row(call_id=with_ref, turns=turns), row(call_id=without_ref, turns=turns)], {}, tmp_path
    ).groups
    assert group.values["wer"] == 0.25
    assert build_report([row(turns=turns)], {}, tmp_path).groups[0].values["wer"] is None


def test_render_markdown_has_one_row_per_group():
    rows = [row(events=[timing(1000)]), row(name="pstn_b", hash=HASH_B), row(is_test=True)]
    markdown = render_markdown(build_report(rows, {}, None))
    lines = markdown.splitlines()
    table = [line for line in lines if line.startswith("| pstn_")]
    assert table == [line for line in table if line.count("|") == lines[2].count("|")]
    assert [line.split(" | ")[0] for line in table] == ["| pstn_b v1 bbbbbbbbbbbb", "| pstn_c v1 cccccccccccc"]
    assert "Excluded: faults 0, test 1, low media rate 0" in markdown


def test_the_committed_review_file_has_the_report_header_and_one_row_per_call():
    path = REPO / "docs/experiments/sp2-real-line/review.csv"
    header, *rows = path.read_text().splitlines()
    assert header == ",".join(REVIEW_COLUMNS)
    assert len(read_review(path)) == len(rows)


def test_postcall_imports_on_its_own():
    result = subprocess.run([sys.executable, "-c", "import kahiye.postcall"], capture_output=True, text=True)
    assert (result.returncode, result.stderr) == (0, "")
