from datetime import timedelta
from pathlib import Path
from string import Template
from typing import Literal

from kahiye.core.email import Email
from kahiye.core.settings import Settings

EmailKind = Literal["invite", "password_reset", "password_changed", "lockout", "member_added", "lookup_auth_failed"]
TEMPLATES = Path(__file__).parent / "templates"


def render_email(kind: EmailKind, to: str, **values: str) -> Email:
    first, _, body = (TEMPLATES / f"{kind}.txt").read_text(encoding="utf-8").partition("\n")
    one_line = {key: " ".join(value.split()) for key, value in values.items()}
    subject = Template(first.removeprefix("Subject:").strip()).substitute(one_line)
    return Email(to=to, subject=subject, text=Template(body.lstrip("\n")).substitute(values))


def duration_text(ttl: timedelta) -> str:
    minutes = int(ttl.total_seconds() // 60)
    count, unit = (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute")
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _origin(settings: Settings) -> str:
    return settings.app_origin.rstrip("/")


def invite_link(settings: Settings, token: str) -> str:
    return f"{_origin(settings)}/invite/{token}"


def reset_link(settings: Settings, token: str) -> str:
    return f"{_origin(settings)}/reset/{token}"


def login_link(settings: Settings) -> str:
    return f"{_origin(settings)}/login"


def settings_link(settings: Settings) -> str:
    return f"{_origin(settings)}/settings"
