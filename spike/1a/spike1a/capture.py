"""Append-only JSONL log of everything Plivo sends us. Raw and unscrubbed: captures/ is gitignored."""

import json
import threading
import time
from pathlib import Path


class Capture:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "events.jsonl"
        self._lock = threading.Lock()

    def record(self, kind: str, **fields) -> dict:
        event = {"t": time.time(), "kind": kind, **fields}
        line = json.dumps(event, ensure_ascii=False, default=str)
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        return event

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
