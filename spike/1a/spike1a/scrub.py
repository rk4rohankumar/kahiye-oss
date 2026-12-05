"""Make captured events safe to commit: fake phone numbers and account ids, silence instead of voice."""

import base64
import json

SIGNATURE_HEADER_PREFIX = "x-plivo-signature"
MULAW_SILENCE = b"\xff"


def _is_signature_header(key: str) -> bool:
    """Every Plivo signature header (V1, V2/-Nonce, V3/-Nonce, Ma-V2, Ma-V3, ...) starts this way."""
    return key.lower().startswith(SIGNATURE_HEADER_PREFIX)


def _formats(digits: str) -> list[str]:
    """Every way a +91 number appears in Plivo payloads: +91XXXXXXXXXX, %2B91..., 91..., and the bare 10 digits."""
    out = ["+" + digits, "%2B" + digits, digits]
    if digits.startswith("91") and len(digits) == 12:
        out.append(digits[2:])
    return out


class Scrubber:
    def __init__(self, numbers: list[str], account_ids: list[str], local_prefixes: list[str] = ()):
        self._local_prefixes = sorted(local_prefixes, key=len, reverse=True)
        pairs: list[tuple[str, str]] = []
        for i, number in enumerate(numbers, start=1):
            real = number.lstrip("+")
            fake = f"91900000{i:04d}"
            pairs.extend(zip(_formats(real), _formats(fake)))
        for account_id in account_ids:
            pairs.append((account_id, account_id[:2] + "X" * (len(account_id) - 2)))
        self._pairs = sorted(pairs, key=lambda p: len(p[0]), reverse=True)

    def event(self, obj):
        if isinstance(obj, dict):
            if obj.get("event") == "media" and isinstance(obj.get("media"), dict) and "payload" in obj["media"]:
                obj = {**obj, "media": {**obj["media"], "payload": _silence_like(obj["media"]["payload"])}}
            return {k: self._field(k, v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.event(v) for v in obj]
        if isinstance(obj, str):
            return self._string(obj)
        return obj

    def _field(self, key: str, value):
        if _is_signature_header(key):
            return "REDACTED"
        # The WebSocket start message carries Plivo's numeric account id, which isn't the MA auth id.
        if key == "accountId" and isinstance(value, str) and value.isdigit():
            return "0" * len(value)
        return self.event(value)

    def _string(self, value: str) -> str:
        for prefix in self._local_prefixes:
            if value.startswith(prefix):
                value = value[len(prefix):]
                break
        stripped = value.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                return json.dumps(self.event(parsed), ensure_ascii=False, separators=(",", ":"))
        for real, fake in self._pairs:
            value = value.replace(real, fake)
        return value


def _silence_like(payload: str) -> str:
    try:
        size = len(base64.b64decode(payload))
    except ValueError:
        size = 0
    return base64.b64encode(MULAW_SILENCE * size).decode()


def trim_media(events: list[dict], max_per_call: int) -> list[dict]:
    """Keep every non-media event, but only the first max_per_call inbound media frames of each call."""
    kept: list[dict] = []
    seen: dict[str, int] = {}
    for e in events:
        if e.get("kind") == "ws_in" and _is_media(e.get("raw", "")):
            call = e.get("call_uuid", "")
            seen[call] = seen.get(call, 0) + 1
            if seen[call] > max_per_call:
                continue
        kept.append(e)
    return kept


def _is_media(raw: str) -> bool:
    try:
        return json.loads(raw).get("event") == "media"
    except (ValueError, AttributeError):
        return False


def find_leaks(
    events: list[dict], numbers: list[str], account_ids: list[str], forbidden: tuple[str, ...] = ()
) -> list[str]:
    """Scan already-scrubbed events for anything that should have been redacted."""
    problems: list[str] = []
    number_formats = [fmt for number in numbers for fmt in _formats(number.lstrip("+"))]
    for i, event in enumerate(events):
        text = json.dumps(event, ensure_ascii=False, default=str)
        for number in number_formats:
            if number in text:
                problems.append(f"event {i}: leaked number {number!r}")
        for account_id in account_ids:
            if account_id in text:
                problems.append(f"event {i}: leaked account id {account_id!r}")
        for term in forbidden:
            if term and term.lower() in text.lower():
                problems.append(f"event {i}: forbidden text {term!r}")
        for key, value in (event.get("headers") or {}).items():
            if _is_signature_header(key) and value != "REDACTED":
                problems.append(f"event {i}: unredacted signature header {key!r}")
        raw = event.get("raw")
        if isinstance(raw, str):
            try:
                message = json.loads(raw)
            except ValueError:
                message = None
            if isinstance(message, dict) and message.get("event") == "media":
                payload = message.get("media", {}).get("payload")
                if payload:
                    try:
                        audio = base64.b64decode(payload)
                    except ValueError:
                        audio = b""
                    if set(audio) - {0xFF}:
                        problems.append(f"event {i}: media payload is not silence")
    return problems
