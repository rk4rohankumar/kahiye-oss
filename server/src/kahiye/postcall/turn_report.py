import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import fmean
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.compiler import load_platform_texts
from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallEvent, CallSnapshot, CallTurn
from kahiye.postcall.wer import normalise, wer

MEDIA_RATE_LOW = 45
TRUNCATION_GAP_MS = 1000
ECHO_WINDOW_MS = 1400
COMPONENTS = ("stt_final", "llm_ttft", "tts_ttfb")
REVIEW_COUNTS = ("false_interruptions", "missed_barge_ins", "truncated_short_replies", "abandoned_turns")
REVIEW_COLUMNS = ("call_id", "cell", "carrier", "handset", "setting", "echo_case", *REVIEW_COUNTS, "notes")
BACKCHANNELS = frozenset(
    word.casefold() for texts in load_platform_texts().locales.values() for word in texts.backchannels
)
COLUMNS = (
    ("calls", "calls"),
    ("reviewed", "reviewed"),
    ("bot turns", "bot_turns"),
    ("turn p50", "turn_p50"),
    ("turn p95", "turn_p95"),
    ("clean p50", "clean_turn_p50"),
    ("clean p95", "clean_turn_p95"),
    ("stop_timeout share", "stop_timeout_share"),
    ("speech_end→final p50", "speech_end_to_final_p50"),
    ("speech_end→final p95", "speech_end_to_final_p95"),
    *((f"{name} p{p}", f"{name}_p{p}") for name in (*COMPONENTS, "ttfa") for p in (50, 95)),
    ("interruptions /100", "interruptions_per_100"),
    ("false int. cand. /100", "false_interruption_candidates_per_100"),
    ("missed barge-in cand. /100", "missed_barge_in_candidates_per_100"),
    ("truncated cand. /100", "truncated_candidates_per_100"),
    *((f"{count.replace('_', ' ')} /100", f"{count}_per_100") for count in REVIEW_COUNTS),
    ("WER", "wer"),
)


@dataclass(frozen=True)
class TurnRowView:
    seq: int
    role: str
    source: str
    text: str
    interrupted: bool
    t_start_ms: int | None
    t_end_ms: int | None


@dataclass(frozen=True)
class EventView:
    seq: int
    type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class CallRow:
    call_id: UUID
    profile_name: str
    profile_version: int
    profile_hash: str
    faulted: bool
    is_test: bool
    latency: dict[str, Any]
    turns: list[TurnRowView]
    events: list[EventView]


@dataclass(frozen=True)
class Review:
    call_id: UUID
    cell: str
    carrier: str
    handset: str
    setting: str
    echo_case: bool
    false_interruptions: int
    missed_barge_ins: int
    truncated_short_replies: int
    abandoned_turns: int


@dataclass(frozen=True)
class Group:
    name: str
    version: int
    hash: str
    calls: int
    reviewed: int
    bot_turns: int
    values: dict[str, float | None]
    echo: dict[str, int] | None


@dataclass(frozen=True)
class Report:
    groups: list[Group]
    excluded: dict[str, int]


async def load_rows(engine: AsyncEngine, tenant_id: UUID, since: datetime) -> list[CallRow]:
    profile = CallSnapshot.compiled["turn_profile"]
    query = (
        select(
            Call.id,
            Call.is_test,
            Call.latency,
            profile["name"].astext,
            profile["version"].as_integer(),
            profile["hash"].astext,
            CallSnapshot.compiled["policies"]["faults"],
        )
        .join(CallSnapshot, CallSnapshot.call_id == Call.id)
        .where(Call.requested_at >= since, Call.ended_at.is_not(None))
        .order_by(Call.requested_at)
    )
    async with tenant_tx(engine, tenant_id) as conn:
        calls = (await conn.execute(query)).all()
        ids = [call[0] for call in calls]
        turn_rows = await conn.execute(
            select(
                CallTurn.call_id,
                CallTurn.seq,
                CallTurn.role,
                CallTurn.source,
                CallTurn.spoken_text,
                CallTurn.interrupted,
                CallTurn.t_start_ms,
                CallTurn.t_end_ms,
            )
            .where(CallTurn.call_id.in_(ids))
            .order_by(CallTurn.seq)
        )
        event_rows = await conn.execute(
            select(CallEvent.call_id, CallEvent.seq, CallEvent.type, CallEvent.payload)
            .where(CallEvent.call_id.in_(ids))
            .order_by(CallEvent.seq)
        )
        turns: dict[UUID, list[TurnRowView]] = {call_id: [] for call_id in ids}
        for t in turn_rows:
            turns[t.call_id].append(
                TurnRowView(t.seq, t.role, t.source, t.spoken_text, t.interrupted, t.t_start_ms, t.t_end_ms)
            )
        events: dict[UUID, list[EventView]] = {call_id: [] for call_id in ids}
        for e in event_rows:
            events[e.call_id].append(EventView(e.seq, e.type, e.payload))
    return [
        CallRow(
            call_id, name, version, hash, faults is not None, is_test, latency or {}, turns[call_id], events[call_id]
        )
        for call_id, is_test, latency, name, version, hash, faults in calls
    ]


def read_review(path: Path) -> dict[UUID, Review]:
    with path.open(newline="") as source:
        rows = list(csv.DictReader(source))
    reviews = [
        Review(
            UUID(row["call_id"]),
            row["cell"],
            row["carrier"],
            row["handset"],
            row["setting"],
            row["echo_case"].strip().casefold() in ("yes", "true", "1"),
            *(int(row[count] or 0) for count in REVIEW_COUNTS),
        )
        for row in rows
    ]
    return {review.call_id: review for review in reviews}


def nearest_rank(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)), 1) - 1]


def per_100(count: int, turns: int) -> float | None:
    return round(100 * count / turns, 1) if turns else None


def bot_turns(row: CallRow) -> list[TurnRowView]:
    return [turn for turn in row.turns if turn.role == "assistant" and turn.source == "llm"]


def is_backchannel(text: str) -> bool:
    words = normalise(text)
    return len(words) <= 1 or all(word in BACKCHANNELS for word in words)


def false_interruptions(row: CallRow) -> int:
    turns = row.turns
    return sum(
        1
        for index, turn in enumerate(turns)
        if turn.role == "assistant"
        and turn.source == "llm"
        and turn.interrupted
        and (index + 1 == len(turns) or turns[index + 1].role != "user" or is_backchannel(turns[index + 1].text))
    )


def within(turn: TurnRowView, at: int | None) -> bool:
    if turn.t_start_ms is None or turn.t_end_ms is None or at is None:
        return False
    return turn.t_start_ms <= at < turn.t_end_ms


def missed_barge_ins(row: CallRow) -> int:
    speaking = [turn for turn in bot_turns(row) if not turn.interrupted]
    return sum(
        1
        for turn in row.turns
        if turn.role == "user"
        and len(normalise(turn.text)) >= 2
        and any(within(bot, turn.t_start_ms) for bot in speaking)
    )


def truncations(row: CallRow) -> int:
    count = 0
    for previous, turn in zip([None, *row.turns], row.turns, strict=False):
        if turn.role != "user":
            continue
        gap = None
        if previous is not None and previous.role == "user" and None not in (previous.t_end_ms, turn.t_end_ms):
            gap = (turn.t_end_ms or 0) - (previous.t_end_ms or 0)
        count += (gap is not None and gap <= TRUNCATION_GAP_MS) or not normalise(turn.text)
    return count


def echo_transcripts(row: CallRow) -> int:
    bots = [turn for turn in row.turns if turn.role == "assistant"]
    count = 0
    for turn in row.turns:
        words = set(normalise(turn.text))
        if turn.role != "user" or not words or turn.t_end_ms is None:
            continue
        window = turn.t_end_ms - ECHO_WINDOW_MS
        heard = [
            set(normalise(bot.text))
            for bot in bots
            if bot.t_start_ms is not None
            and bot.t_end_ms is not None
            and bot.t_start_ms <= turn.t_end_ms
            and bot.t_end_ms >= window
        ]
        count += any(len(words & spoken) * 2 >= len(words) for spoken in heard)
    return count


def disclosure_talk_overs(row: CallRow) -> int:
    disclosure = next((turn for turn in row.turns if turn.role == "assistant" and turn.source == "system"), None)
    if disclosure is None:
        return 0
    return sum(1 for turn in row.turns if turn.role == "user" and within(disclosure, turn.t_start_ms))


def timings(row: CallRow) -> list[dict[str, Any]]:
    return [event.payload for event in row.events if event.type == "turn_timing"]


def exclusion(row: CallRow) -> str | None:
    if row.faulted:
        return "faults"
    if row.is_test:
        return "test"
    p5 = row.latency.get("media_in_per_s_p5")
    if any(event.type == "media_rate_low" for event in row.events) or (p5 is not None and p5 < MEDIA_RATE_LOW):
        return "low_media_rate"
    return None


def group_values(rows: list[CallRow], review: dict[UUID, Review], refs: Path | None) -> dict[str, float | None]:
    pooled = [timing for row in rows for timing in timings(row)]
    latencies = [timing["latency_ms"] for timing in pooled]
    clean = [t["latency_ms"] for t in pooled if not t["fallback"] and t["ended_by"] != "stop_timeout"]
    finals = [t["speech_end_to_final_ms"] for t in pooled if t["speech_end_to_final_ms"] is not None]
    turns = sum(len(bot_turns(row)) for row in rows)
    values: dict[str, float | None] = {}
    for key, series in (("turn", latencies), ("clean_turn", clean), ("speech_end_to_final", finals)):
        for p in (50, 95):
            values[f"{key}_p{p}"] = nearest_rank(series, p)
    stop_timeouts = sum(t["ended_by"] == "stop_timeout" for t in pooled)
    values["stop_timeout_share"] = round(stop_timeouts / len(pooled), 2) if pooled else None
    for name in COMPONENTS:
        for p in (50, 95):
            key = f"{name}_p{p}"
            values[key] = nearest_rank([row.latency[key] for row in rows if key in row.latency], p)
    ttfa = [row.latency["ttfa_ms"] for row in rows if "ttfa_ms" in row.latency]
    values["ttfa_p50"], values["ttfa_p95"] = nearest_rank(ttfa, 50), nearest_rank(ttfa, 95)
    values["interruptions_per_100"] = per_100(sum(row.latency.get("interruptions", 0) for row in rows), turns)
    values["false_interruption_candidates_per_100"] = per_100(sum(map(false_interruptions, rows)), turns)
    values["missed_barge_in_candidates_per_100"] = per_100(sum(map(missed_barge_ins, rows)), turns)
    values["truncated_candidates_per_100"] = per_100(sum(map(truncations, rows)), turns)
    reviewed = [row for row in rows if row.call_id in review]
    reviewed_turns = sum(len(bot_turns(row)) for row in reviewed)
    for count in REVIEW_COUNTS:
        values[f"{count}_per_100"] = per_100(
            sum(getattr(review[row.call_id], count) for row in reviewed), reviewed_turns
        )
    scores = []
    for row in rows:
        if refs is not None and (ref := refs / f"{row.call_id}.txt").exists():
            said = " ".join(turn.text for turn in row.turns if turn.role == "user")
            scores.append(wer(ref.read_text(encoding="utf-8"), said))
    values["wer"] = round(fmean(scores), 3) if scores else None
    return values


def echo_section(rows: list[CallRow], review: dict[UUID, Review]) -> dict[str, int] | None:
    echo = [row for row in rows if row.call_id in review and review[row.call_id].echo_case]
    if not echo:
        return None
    return {
        "calls": len(echo),
        "bot_turns": sum(len(bot_turns(row)) for row in echo),
        "false_interruption_candidates": sum(map(false_interruptions, echo)),
        "false_interruptions_reviewed": sum(review[row.call_id].false_interruptions for row in echo),
        "echo_transcripts": sum(map(echo_transcripts, echo)),
        "disclosure_talk_overs": sum(map(disclosure_talk_overs, echo)),
    }


def build_report(rows: list[CallRow], review: dict[UUID, Review], refs: Path | None) -> Report:
    excluded = {"faults": 0, "test": 0, "low_media_rate": 0}
    groups: dict[tuple[str, int, str], list[CallRow]] = {}
    for row in rows:
        if (reason := exclusion(row)) is not None:
            excluded[reason] += 1
        else:
            groups.setdefault((row.profile_name, row.profile_version, row.profile_hash), []).append(row)
    return Report(
        [
            Group(
                name,
                version,
                hash,
                len(members),
                sum(row.call_id in review for row in members),
                sum(len(bot_turns(row)) for row in members),
                group_values(members, review, refs),
                echo_section(members, review),
            )
            for (name, version, hash), members in sorted(groups.items())
        ],
        excluded,
    )


def cell(value: float | None) -> str:
    if value is None:
        return "-"
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def render_markdown(report: Report) -> str:
    lines = [
        "# Turn-taking comparison",
        "",
        "| profile | " + " | ".join(title for title, _ in COLUMNS) + " |",
        "|---" * (len(COLUMNS) + 1) + "|",
    ]
    for group in report.groups:
        label = f"{group.name} v{group.version} {group.hash.removeprefix('sha256:')[:12]}"
        counts = {"calls": group.calls, "reviewed": group.reviewed, "bot_turns": group.bot_turns}
        values = [cell(counts[key] if key in counts else group.values[key]) for _, key in COLUMNS]
        lines.append(f"| {label} | " + " | ".join(values) + " |")
    excluded = report.excluded
    lines += [
        "",
        f"Excluded: faults {excluded['faults']}, test {excluded['test']}, low media rate {excluded['low_media_rate']}",
    ]
    echo = [group for group in report.groups if group.echo is not None]
    if echo:
        keys = list(echo[0].echo or {})
        lines += ["", "## Echo case", "", "| profile | " + " | ".join(keys) + " |", "|---" * (len(keys) + 1) + "|"]
        for group in echo:
            label = f"{group.name} v{group.version} {group.hash.removeprefix('sha256:')[:12]}"
            lines.append(f"| {label} | " + " | ".join(str((group.echo or {})[key]) for key in keys) + " |")
    return "\n".join(lines) + "\n"
