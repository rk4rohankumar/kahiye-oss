import pytest

from kahiye.core.settings import Settings
from kahiye.core.urls import VoiceUrlError, voice_url

DEV = Settings(env="dev", voice_base_url="https://voice.example.test")


def test_voice_url_uses_the_configured_base():
    assert voice_url(DEV, "/plivo/answer") == "https://voice.example.test/plivo/answer"
    trailing = Settings(env="dev", voice_base_url="https://voice.example.test/")
    assert voice_url(trailing, "/plivo/hangup") == "https://voice.example.test/plivo/hangup"


def test_voice_url_defaults_to_the_voice_host_of_base_domain():
    prod = Settings(env="prod", base_domain="example.test")
    assert voice_url(prod, "/plivo/answer") == "https://voice.example.test/plivo/answer"


def test_websocket_urls_swap_the_scheme():
    assert voice_url(DEV, "/plivo/media/tok", websocket=True) == "wss://voice.example.test/plivo/media/tok"
    local = Settings(env="test", voice_base_url="http://127.0.0.1:8101")
    assert voice_url(local, "/plivo/media/tok", websocket=True) == "ws://127.0.0.1:8101/plivo/media/tok"
    assert voice_url(local, "/plivo/answer") == "http://127.0.0.1:8101/plivo/answer"


def test_voice_url_refuses_relative_paths_and_a_missing_base():
    assert issubclass(VoiceUrlError, ValueError)
    with pytest.raises(VoiceUrlError, match="path must start with /"):
        voice_url(DEV, "plivo/answer")
    for settings in (Settings(env="dev"), Settings(env="prod")):
        with pytest.raises(VoiceUrlError, match="set KAHIYE_VOICE_BASE_URL or KAHIYE_BASE_DOMAIN"):
            voice_url(settings, "/plivo/answer")
