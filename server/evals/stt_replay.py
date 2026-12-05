"""Replay a recorded call's caller channel through Sarvam at 8000 and 16000 Hz and print the WER per arm.

Owner-run: uv run python evals/stt_replay.py --wav <stereo.wav> --ref <ref.txt> --rate 8000 --rate 16000
"""

import argparse
import asyncio
import io
import wave
from importlib.resources import files
from pathlib import Path

import audioop
import numpy as np
import soxr
from pipecat.frames.frames import EndFrame, Frame, InputAudioRawFrame, TranscriptionFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

from kahiye.contracts import TurnProfile
from kahiye.contracts.compiled import SttPlan
from kahiye.core.settings import load_settings
from kahiye.engine.pipeline import sarvam_stt
from kahiye.postcall.wer import normalise, wer

CHUNK_S = 0.02
TAIL_S = 3.0


def caller_channel(wav_bytes: bytes) -> bytes:
    with wave.open(io.BytesIO(wav_bytes)) as reader:
        if (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) != (2, 2, 8000):
            raise ValueError("the recording must be 8 kHz 16-bit stereo")
        return audioop.tomono(reader.readframes(reader.getnframes()), 2, 1, 0)


def resample_for(rate: int, pcm8k: bytes) -> bytes:
    if rate == 8000:
        return pcm8k
    return soxr.resample(np.frombuffer(pcm8k, dtype=np.int16), 8000, rate).tobytes()


def arm(rate: int) -> TurnProfile:
    profile = TurnProfile.model_validate_json((files("kahiye") / "profiles" / "pstn_c.json").read_text())
    return profile.model_copy(update={"stt": profile.stt.model_copy(update={"sample_rate": rate})})


class Finals(FrameProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self.texts.append(frame.text)
        await self.push_frame(frame, direction)


async def transcribe(api_key: str, locale: str, rate: int, pcm: bytes) -> str:
    finals = Finals()
    stt = sarvam_stt(api_key, SttPlan(language_code=locale), arm(rate))
    worker = PipelineWorker(
        Pipeline([stt, finals]), params=PipelineParams(audio_in_sample_rate=rate), enable_rtvi=False
    )

    async def feed() -> None:
        step = int(rate * CHUNK_S) * 2
        for index in range(0, len(pcm), step):
            await worker.queue_frame(InputAudioRawFrame(pcm[index : index + step], rate, 1))
            await asyncio.sleep(CHUNK_S)
        await asyncio.sleep(TAIL_S)
        await worker.queue_frame(EndFrame())

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await asyncio.gather(runner.run(), feed())
    return " ".join(finals.texts)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--ref", type=Path, required=True)
    parser.add_argument("--rate", type=int, choices=[8000, 16000], action="append", required=True)
    parser.add_argument("--locale", default="hi-IN")
    args = parser.parse_args()
    settings = load_settings()
    settings.require("sarvam_api_key")
    assert settings.sarvam_api_key is not None
    pcm8k, ref = caller_channel(args.wav.read_bytes()), args.ref.read_text(encoding="utf-8")
    print("rate,wer,words")
    for rate in args.rate:
        heard = await transcribe(
            settings.sarvam_api_key.get_secret_value(), args.locale, rate, resample_for(rate, pcm8k)
        )
        print(f"{rate},{wer(ref, heard):.3f},{len(normalise(ref))}")


if __name__ == "__main__":
    asyncio.run(main())
