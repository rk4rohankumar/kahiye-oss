"""Spike settings, read from the repository-root .env (gitignored), where NGROK_AUTHTOKEN also lives."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parents[1]
PHONE_RE = re.compile(r"^\+\d{11,15}$")
PHONE_VARS = ("SPIKE_DEV_NUMBER", "SPIKE_MY_PHONE", "SPIKE_SECOND_PHONE")


@dataclass(frozen=True)
class Settings:
    public_url: str
    plivo_auth_id: str
    plivo_auth_token: str
    sarvam_api_key: str
    anthropic_api_key: str
    dev_number: str
    my_phone: str
    second_phone: str
    in_rate: int
    capture_dir: Path

    @property
    def public_wss(self) -> str:
        return "wss://" + self.public_url.removeprefix("https://")


def load(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or REPO_ROOT / ".env")
    in_rate = int(os.environ.get("SPIKE_IN_RATE", "16000"))
    if in_rate not in (8000, 16000):
        raise ValueError("SPIKE_IN_RATE must be 8000 or 16000")
    public_url = os.environ["SPIKE_PUBLIC_URL"].rstrip("/")
    if not public_url.startswith("https://"):
        raise ValueError("SPIKE_PUBLIC_URL must start with https://")
    phones = {name: os.environ[name] for name in PHONE_VARS}
    for name, value in phones.items():
        if not PHONE_RE.match(value):
            raise ValueError(f"{name} must be E.164 (e.g. +919000000081), got {value!r}")
    return Settings(
        public_url=public_url,
        plivo_auth_id=os.environ["PLIVO_AUTH_ID"],
        plivo_auth_token=os.environ["PLIVO_AUTH_TOKEN"],
        sarvam_api_key=os.environ["SARVAM_API_KEY"],
        anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
        dev_number=phones["SPIKE_DEV_NUMBER"],
        my_phone=phones["SPIKE_MY_PHONE"],
        second_phone=phones["SPIKE_SECOND_PHONE"],
        in_rate=in_rate,
        capture_dir=Path(os.environ.get("SPIKE_CAPTURE_DIR", str(ROOT / "captures"))),
    )
