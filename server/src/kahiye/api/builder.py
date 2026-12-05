import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from functools import cache
from importlib.resources import files
from uuid import UUID

from fastapi import APIRouter, Response

from kahiye.api.auth_routes import enforce
from kahiye.api.configs import PLURALS, Deps, Reader, Writer, mapped
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.audio.fallback import wav_8k
from kahiye.audio.prerender import audio_readiness
from kahiye.audio.speech import SpeechError
from kahiye.auth import throttle
from kahiye.contracts import AudioReadiness, VersionDetail, VoiceOption, VoiceSample
from kahiye.tenants import configs
from kahiye.tenants.configs import Kind


@cache
def catalogue() -> list[VoiceOption]:
    raw = json.loads((files("kahiye") / "locales" / "voices.json").read_text(encoding="utf-8"))
    return [VoiceOption.model_validate(voice) for voice in raw["voices"]]


def sample_key(caller: Principal) -> str:
    assert caller.actor.id is not None
    if caller.actor.kind == "api_key":
        return throttle.voice_sample_api_key_key(caller.actor.id)
    return throttle.voice_sample_user_key(caller.actor.id)


def check_voice(body: VoiceSample) -> None:
    voice = next((v for v in catalogue() if v.speaker == body.voice.speaker), None)
    if voice is None or body.locale not in voice.locales:
        detail = [{"loc": ["body", "voice", "speaker"], "msg": "not a voice for this locale", "type": "unknown_voice"}]
        raise ApiError(422, "validation_failed", "the request is invalid", detail)


def version_route(kind: Kind) -> Callable[..., Awaitable[VersionDetail]]:
    async def get_version(config_id: UUID, version_id: UUID, deps: Deps, caller: Reader) -> VersionDetail:
        async with mapped():
            found = await configs.get_version(deps.db, caller.tenant_id, kind, config_id, version_id)
        return VersionDetail(**asdict(found))

    return get_version


async def agent_audio(config_id: UUID, deps: Deps, caller: Reader) -> list[AudioReadiness]:
    async with mapped():
        await configs.get(deps.db, caller.tenant_id, "agent", config_id)
    return [AudioReadiness(**asdict(row)) for row in await audio_readiness(deps.db, caller.tenant_id, config_id)]


async def list_voices(_caller: Reader) -> list[VoiceOption]:
    return catalogue()


async def voice_sample(body: VoiceSample, deps: Deps, caller: Writer) -> Response:
    check_voice(body)
    await enforce(deps, sample_key(caller), throttle.VOICE_SAMPLE_USER)
    try:
        ulaw = await deps.speech.synthesise(body.text, body.locale, body.voice)
    except SpeechError as err:
        raise ApiError(503, "speech_unavailable", "voice samples are not available right now") from err
    return Response(wav_8k(ulaw), media_type="audio/wav")


def mount(router: APIRouter) -> None:
    for kind, plural in PLURALS.items():
        router.add_api_route(f"/{plural}/{{config_id}}/versions/{{version_id}}", version_route(kind), methods=["GET"])
    router.add_api_route("/agents/{config_id}/audio", agent_audio, methods=["GET"])
    router.add_api_route("/voices", list_voices, methods=["GET"])
    router.add_api_route("/voices/sample", voice_sample, methods=["POST"])
