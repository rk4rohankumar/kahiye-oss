from xml.sax.saxutils import escape, quoteattr

HEADER = '<?xml version="1.0" encoding="UTF-8"?>'


def stream_xml(ws_url: str, status_callback_url: str, stream_timeout_s: int) -> str:
    return (
        f'{HEADER}<Response><Stream bidirectional="true" keepCallAlive="true" audioTrack="inbound" '
        f'contentType="audio/x-mulaw;rate=8000" streamTimeout="{stream_timeout_s}" '
        f'statusCallbackUrl={quoteattr(status_callback_url)} statusCallbackMethod="POST">'
        f"{escape(ws_url)}</Stream></Response>"
    )


def busy_xml(dial_e164: str, caller_id_e164: str, play_url: str | None = None) -> str:
    play = "" if play_url is None else f"<Play>{escape(play_url)}</Play>"
    return (
        f"{HEADER}<Response>{play}<Dial callerId={quoteattr(caller_id_e164.removeprefix('+'))}>"
        f"<Number>{escape(dial_e164.removeprefix('+'))}</Number></Dial></Response>"
    )


def transfer_dial_xml(caller_id_e164: str, target_e164: str) -> str:
    return busy_xml(target_e164, caller_id_e164)


def hangup_xml() -> str:
    return f"{HEADER}<Response><Hangup/></Response>"
