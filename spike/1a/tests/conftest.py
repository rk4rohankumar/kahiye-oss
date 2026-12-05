import pytest

from spike1a.capture import Capture
from spike1a.config import Settings

PUBLIC = "https://spike-test.ngrok-free.app"
TOKEN = "test-auth-token"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        public_url=PUBLIC,
        plivo_auth_id="MAABCDEFGHIJKLMNOPQR",
        plivo_auth_token=TOKEN,
        sarvam_api_key="sarvam-dummy",
        anthropic_api_key="anthropic-dummy",
        dev_number="+919000000081",
        my_phone="+919000000082",
        second_phone="+919000000083",
        in_rate=16000,
        capture_dir=tmp_path / "captures",
    )


@pytest.fixture
def capture(settings) -> Capture:
    return Capture(settings.capture_dir)
