from urllib.parse import quote

from kahiye.core.settings import LOCAL, Settings

WEBSOCKET_SCHEMES = {"https://": "wss://", "http://": "ws://"}


class VoiceUrlError(ValueError):
    pass


def voice_url(settings: Settings, path: str, *, websocket: bool = False, browser: bool = False) -> str:
    if browser and settings.env in LOCAL:
        base = f"http://127.0.0.1:{settings.engine_port}"
    else:
        base = settings.voice_base_url
    if base is None:
        raise VoiceUrlError("no voice host: set KAHIYE_VOICE_BASE_URL or KAHIYE_BASE_DOMAIN")
    if not path.startswith("/"):
        raise VoiceUrlError(f"path must start with /: {path!r}")
    url = base.rstrip("/") + path
    if websocket:
        scheme = "https://" if url.startswith("https://") else "http://"
        url = WEBSOCKET_SCHEMES[scheme] + url.removeprefix(scheme)
    return url


def webrtc_offer_url(settings: Settings, replica: str, token: str) -> str:
    return voice_url(settings, f"/webrtc/{quote(replica, safe='')}/offer?token={quote(token, safe='')}", browser=True)
