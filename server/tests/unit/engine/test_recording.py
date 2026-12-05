import io
import struct
import wave
from datetime import date

import pytest

from kahiye.engine.recording import retention_tag, stereo_wav, trim_to_first_bot_sample

FLOOR = {"floor_from": date(2027, 5, 13), "floor_days": 365}


def stereo(*frames: tuple[int, int]) -> bytes:
    return b"".join(struct.pack("<hh", caller, bot) for caller, bot in frames)


@pytest.mark.parametrize("days", [30, 90, 365, 730])
def test_retention_tag_is_the_tenant_setting_before_the_floor_date(days):
    assert retention_tag(days, attested=False, today=date(2027, 5, 12), **FLOOR) == f"{days}d"


@pytest.mark.parametrize(("days", "tag"), [(30, "365d"), (90, "365d"), (180, "365d"), (365, "365d"), (730, "730d")])
def test_retention_tag_is_raised_to_the_floor_after_it(days, tag):
    assert retention_tag(days, attested=False, today=date(2027, 5, 13), **FLOOR) == tag


def test_attested_tenant_keeps_its_shorter_tag():
    assert retention_tag(90, attested=True, today=date(2027, 5, 13), **FLOOR) == "90d"
    assert (
        retention_tag(90, attested=False, today=date(2027, 5, 13), floor_from=date(2027, 5, 13), floor_days=60) == "90d"
    )


def test_trim_starts_at_the_first_bot_sample():
    audio = stereo((5, 0), (-7, 0), (1, 3), (2, 0), (0, -4))
    assert trim_to_first_bot_sample(audio) == stereo((1, 3), (2, 0), (0, -4))
    assert trim_to_first_bot_sample(stereo((5, 0), (6, 0))) == b""
    assert trim_to_first_bot_sample(stereo((0, 9))) == stereo((0, 9))


def test_stereo_wav_is_8k_16bit_two_channels():
    audio = stereo((1, 2), (3, 4))
    with wave.open(io.BytesIO(stereo_wav(audio))) as reader:
        assert (reader.getnchannels(), reader.getsampwidth(), reader.getframerate(), reader.getnframes()) == (
            2,
            2,
            8000,
            2,
        )
        assert reader.readframes(2) == audio
