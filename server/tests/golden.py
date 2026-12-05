import json
from pathlib import Path
from typing import Any

GOLDEN_DIR = Path(__file__).parent / "fixtures" / "plivo" / "golden"


def golden_events(kind: str) -> list[dict[str, Any]]:
    lines = (GOLDEN_DIR / "events.scrubbed.jsonl").read_text().splitlines()
    return [event for event in map(json.loads, lines) if event["kind"] == kind]
