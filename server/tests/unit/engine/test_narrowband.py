import math

import numpy as np

from kahiye.engine.media import NARROW_RATE, Narrowband

RATE = 16000
CHUNK = RATE // 50


def sine(freq: float, rate: int = RATE, seconds: float = 1.0, dbfs: float = -6.0) -> np.ndarray:
    t = np.arange(round(rate * seconds)) / rate
    return (10 ** (dbfs / 20) * 32767 * np.sin(2 * math.pi * freq * t)).astype(np.int16)


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


async def squeeze(samples: np.ndarray, rate: int = RATE) -> np.ndarray:
    narrow, chunk, out = Narrowband(rate), rate // 50, b""
    for index in range(0, len(samples), chunk):
        out += await narrow(samples[index : index + chunk].tobytes())
    return np.frombuffer(out, dtype=np.int16)


async def test_narrowband_removes_energy_above_4_khz():
    tone = sine(6000)
    assert rms(await squeeze(tone)) < 0.05 * rms(tone)


async def test_narrowband_keeps_speech_band():
    tone = sine(1000)
    assert rms(await squeeze(tone)) > 0.8 * rms(tone)


async def test_narrowband_keeps_rate_and_length():
    one, five = sine(1000), sine(1000, seconds=5)
    assert len(one) == 50 * CHUNK
    for tone in (one, five):
        held = len(tone) - len(await squeeze(tone))
        assert 0 <= held <= 0.2 * RATE


async def test_out_path_companding_is_audible():
    tone = sine(1000, rate=NARROW_RATE, dbfs=-40)
    out = await squeeze(tone, rate=NARROW_RATE)
    assert len(out) == len(tone)
    noise = out.astype(np.float64) - tone.astype(np.float64)
    snr = 20 * math.log10(rms(tone) / rms(noise))
    assert 20 < snr < 45
