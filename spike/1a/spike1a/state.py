"""Experiment mode, read by the webhooks on every request so switching needs no restart."""

import json
from pathlib import Path

DEFAULT = {"answer": "stream", "delay_s": 0.0, "ws": "normal", "ws_after_s": 20.0}
ANSWER_MODES = {"stream", "delay", "http503", "stream_redirect", "badws_redirect"}
WS_MODES = {"normal", "close_after", "kill_after"}


class ModeStore:
    def __init__(self, path: Path):
        self.path = path

    def get(self) -> dict:
        if not self.path.exists():
            return dict(DEFAULT)
        return {**DEFAULT, **json.loads(self.path.read_text())}

    def set(self, **changes) -> dict:
        mode = {**self.get(), **{k: v for k, v in changes.items() if v is not None}}
        if mode["answer"] not in ANSWER_MODES:
            raise ValueError(f"answer must be one of {sorted(ANSWER_MODES)}")
        if mode["ws"] not in WS_MODES:
            raise ValueError(f"ws must be one of {sorted(WS_MODES)}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(mode))
        return mode

    def reset(self) -> dict:
        self.path.unlink(missing_ok=True)
        return dict(DEFAULT)
