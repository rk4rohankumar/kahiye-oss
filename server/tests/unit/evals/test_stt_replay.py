import struct

import pytest
from stt_replay import arm, caller_channel, resample_for

from kahiye.engine.pipeline import in_rate
from kahiye.engine.recording import stereo_wav


def test_caller_channel_is_the_left_channel():
    stereo = struct.pack("<6h", 100, -9, 200, -9, 300, -9)
    assert caller_channel(stereo_wav(stereo)) == struct.pack("<3h", 100, 200, 300)
    with pytest.raises(ValueError, match="8 kHz 16-bit stereo"):
        caller_channel(stereo_wav(stereo, rate=16000))


def test_resample_for_8000_is_identity():
    pcm = struct.pack("<4h", 1, 2, 3, 4) * 400
    assert resample_for(8000, pcm) is pcm
    assert len(resample_for(16000, pcm)) == 2 * len(pcm)


@pytest.mark.parametrize("rate", [8000, 16000])
def test_each_arm_is_pstn_c_at_one_input_rate(rate):
    profile = arm(rate)
    assert (profile.name, in_rate(profile), profile.stt.sarvam_endpointing) == ("pstn_c", rate, "vad")
