import base64
from uuid import UUID

import pytest
from pydantic import ValidationError

from kahiye.core.settings import Settings
from kahiye.core.tokens import TEST_TTL_S, TokenExpired, mint_token, verify_token
from kahiye.core.urls import webrtc_offer_url

CALL_ID = UUID("00000000-0000-4000-8000-000000000001")
TENANT_ID = UUID("0199a6f0-0000-7000-8000-000000000010")
NOW = 1790500516.5


def test_ice_servers_default_is_google_stun():
    assert Settings(env="test").ice_server_urls() == ["stun:stun.l.google.com:19302"]


def test_ice_servers_none_means_host_candidates_only():
    assert Settings(env="test", webrtc_ice_servers="none").ice_server_urls() == []


def test_ice_servers_list_is_split_and_stripped():
    s = Settings(env="test", webrtc_ice_servers="stun:a:3478, turn:b:3478")
    assert s.ice_server_urls() == ["stun:a:3478", "turn:b:3478"]


def test_malformed_ice_server_refuses_boot():
    with pytest.raises(ValidationError, match="webrtc_ice_servers"):
        Settings(env="test", webrtc_ice_servers="http://x")


def test_browser_offer_url_is_loopback_engine_in_dev_and_test():
    s = Settings(env="dev", voice_base_url="https://x.ngrok-free.dev", engine_port=8101)
    assert webrtc_offer_url(s, "local", "v1.T") == "http://127.0.0.1:8101/webrtc/local/offer?token=v1.T"


def test_browser_offer_url_uses_the_voice_host_when_deployed():
    s = Settings(env="prod", base_domain="example.test")
    assert webrtc_offer_url(s, "h1a", "v1.T") == "https://voice.example.test/webrtc/h1a/offer?token=v1.T"


def test_test_token_lives_five_minutes():
    key = base64.b64encode(bytes(range(32))).decode()
    s = Settings.model_validate({"env": "test", "token_active_kid": 1, "kahiye_token_key_1": key})
    assert TEST_TTL_S == 300
    token = mint_token(s, call_id=CALL_ID, tenant_id=TENANT_ID, purpose="test", ttl_s=TEST_TTL_S, now=NOW)
    assert verify_token(s, token, purpose="test", now=NOW + 299).call_id == CALL_ID
    with pytest.raises(TokenExpired):
        verify_token(s, token, purpose="test", now=NOW + 301)


def test_browser_offer_url_quotes_replica_and_token():
    s = Settings(env="prod", base_domain="example.test")
    assert (
        webrtc_offer_url(s, "h 1/a", "v1.T+x&y=z")
        == "https://voice.example.test/webrtc/h%201%2Fa/offer?token=v1.T%2Bx%26y%3Dz"
    )


def test_ice_servers_load_from_the_environment(monkeypatch):
    monkeypatch.setenv("KAHIYE_WEBRTC_ICE_SERVERS", "stun:a:3478, turns:b:5349")
    assert Settings(env="test").ice_server_urls() == ["stun:a:3478", "turns:b:5349"]
    monkeypatch.setenv("KAHIYE_WEBRTC_ICE_SERVERS", "none")
    assert Settings(env="test").ice_server_urls() == []
