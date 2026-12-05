"""Plivo XML documents used by the spike. Hand-rendered so every attribute is explicit."""

from xml.sax.saxutils import escape, quoteattr

HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
STREAM_CONTENT_TYPE = "audio/x-mulaw;rate=8000"


def stream(ws_url: str, status_url: str, *, redirect_url: str | None = None, stream_timeout_s: int = 1800) -> str:
    parts = [
        HEADER,
        "<Response>",
        '<Stream bidirectional="true" keepCallAlive="true" audioTrack="inbound" '
        f'contentType="{STREAM_CONTENT_TYPE}" streamTimeout="{stream_timeout_s}" '
        f'statusCallbackUrl={quoteattr(status_url)} statusCallbackMethod="POST">{escape(ws_url)}</Stream>',
    ]
    if redirect_url is not None:
        parts.append(f'<Redirect method="POST">{escape(redirect_url)}</Redirect>')
    parts.append("</Response>")
    return "".join(parts)


def speak(text: str) -> str:
    return f"{HEADER}<Response><Speak>{escape(text)}</Speak><Hangup/></Response>"


def dial(number: str, caller_id: str) -> str:
    return (
        f'{HEADER}<Response><Dial callerId="{caller_id.lstrip("+")}">'
        f"<Number>{number.lstrip('+')}</Number></Dial></Response>"
    )
