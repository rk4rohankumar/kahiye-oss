"""Latency summary from captures/events.jsonl."""

import math
from collections import defaultdict


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(p / 100 * len(ordered)) - 1)
    return ordered[index]


def _summary(values: list[float]) -> dict:
    return {"n": len(values), "p50": percentile(values, 50), "p95": percentile(values, 95)}


def report(events: list[dict], calls: set[str] | None = None, exclude: set[str] | None = None) -> dict:
    def selected(call: str | None) -> bool:
        if not call:
            return False
        if calls is not None and call not in calls:
            return False
        if exclude is not None and call in exclude:
            return False
        return True

    answered: dict[str, float] = {}
    first_audio: dict[str, float] = {}
    turns: list[float] = []
    first_bot_speech: list[float] = []
    services: dict[str, list[float]] = defaultdict(list)
    for e in events:
        kind = e.get("kind")
        call = e.get("call_uuid")
        if kind == "answer" and selected(call):
            answered.setdefault(call, e["t"])
        elif kind == "ws_out" and e.get("event") == "playAudio" and call:
            first_audio.setdefault(call, e["t"])
        elif kind == "turn_latency" and selected(call):
            turns.append(e["seconds"] * 1000)
        elif kind == "first_bot_speech" and selected(call):
            first_bot_speech.append(e["seconds"] * 1000)
        elif kind == "service_latency" and selected(call):
            # PipelineWorker sends a 0.0 with no model for every service at pipeline start; it isn't a sample.
            if e.get("seconds") == 0 and e.get("model") is None:
                continue
            # Pipecat names instances Class#N with a process-wide counter; group by class.
            services[f"{e['processor'].split('#')[0]}:{e['metric']}"].append(e["seconds"] * 1000)
    call_list = [
        {"call_uuid": call, "ttfa_ms": round((first_audio[call] - t0) * 1000) if call in first_audio else None}
        for call, t0 in answered.items()
    ]
    ttfa_values = [c["ttfa_ms"] for c in call_list if c["ttfa_ms"] is not None]
    return {
        "calls": call_list,
        "ttfa_ms": _summary(ttfa_values),
        "first_bot_speech_ms": _summary(first_bot_speech),
        "turn_ms": _summary(turns),
        "service_ms": {name: _summary(values) for name, values in sorted(services.items())},
    }
