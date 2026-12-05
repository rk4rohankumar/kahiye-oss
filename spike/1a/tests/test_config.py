import pytest

from spike1a.config import load

ENV_VARS = [
    "SPIKE_PUBLIC_URL", "PLIVO_AUTH_ID", "PLIVO_AUTH_TOKEN", "SARVAM_API_KEY", "ANTHROPIC_API_KEY",
    "SPIKE_DEV_NUMBER", "SPIKE_MY_PHONE", "SPIKE_SECOND_PHONE", "SPIKE_IN_RATE", "SPIKE_CAPTURE_DIR",
]

BASE_ENV = (
    "SPIKE_PUBLIC_URL=https://h.example\n"
    "PLIVO_AUTH_ID=MAABCDEFGHIJKLMNOPQR\n"
    "PLIVO_AUTH_TOKEN=tok\n"
    "SARVAM_API_KEY=sarvam\n"
    "ANTHROPIC_API_KEY=anthropic\n"
    "SPIKE_DEV_NUMBER=+919000000081\n"
    "SPIKE_MY_PHONE=+919000000082\n"
    "SPIKE_SECOND_PHONE=+919000000083\n"
)


def _clear(monkeypatch):
    # load_dotenv never overrides an already-set env var, so the previous test's (or the
    # developer's shell) values must be cleared first for env_file to take effect.
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_load_accepts_valid_e164_numbers(tmp_path, monkeypatch):
    _clear(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(BASE_ENV)
    s = load(env_file=env_file)
    assert (s.dev_number, s.my_phone, s.second_phone) == ("+919000000081", "+919000000082", "+919000000083")


def test_load_rejects_malformed_phone_number(tmp_path, monkeypatch):
    _clear(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(BASE_ENV.replace("SPIKE_MY_PHONE=+919000000082", "SPIKE_MY_PHONE=+91 90000 00082"))
    with pytest.raises(ValueError, match="SPIKE_MY_PHONE"):
        load(env_file=env_file)
