import pytest
from fixtures import PERSONA_FULL, PERSONA_MINIMAL
from pydantic import ValidationError

from kahiye.contracts import FallbackVoice, PersonaConfig, Voice


def test_persona_defaults_and_round_trip():
    persona = PersonaConfig.model_validate(PERSONA_MINIMAL)
    assert persona.schema_version == 1
    assert persona.voice_by_language["en-IN"] == Voice(provider="sarvam", model="bulbul:v3", speaker="shubh")
    assert (persona.greeting_style, persona.honorifics, persona.fallback_voice) == ({}, {}, None)
    fallback = FallbackVoice(voice_id="voice-test-1")
    assert (fallback.provider, fallback.model, fallback.stability, fallback.style) == (
        "elevenlabs",
        "eleven_flash_v2_5",
        0.75,
        0.0,
    )
    for payload in (PERSONA_MINIMAL, PERSONA_FULL):
        persona = PersonaConfig.model_validate(payload)
        assert PersonaConfig.model_validate(persona.model_dump(mode="json")) == persona
        assert PersonaConfig.model_validate_json(persona.model_dump_json()) == persona
    assert PersonaConfig.model_validate(PERSONA_FULL).model_dump(mode="json") == PERSONA_FULL


@pytest.mark.parametrize(
    "change, message",
    [
        ({"languages": ["en-IN", "hi-IN"]}, "voice_by_language is missing hi-IN"),
        ({"languages": ["en-IN", "en-IN"]}, "duplicate languages: en-IN"),
        ({"languages": []}, "at least 1 item"),
        ({"fallback_voice": {"voice_id": "voice-test-1", "stability": 0.5}}, "greater than or equal to 0.75"),
        ({"fallback_voice": {"voice_id": "voice-test-1", "style": 0.3}}, "less than or equal to 0"),
        ({"voice_by_language": {"en-IN": {"speaker": "shubh", "pace": 3.0}}}, "less than or equal to 2"),
        ({"voice_by_language": {"en-IN": {"speaker": "shubh", "provider": "elevenlabs"}}}, "Input should be 'sarvam'"),
        ({"schema_version": 2}, "Input should be 1"),
        ({"display_name": ""}, "at least 1 character"),
    ],
)
def test_persona_validators(change, message):
    with pytest.raises(ValidationError, match=message):
        PersonaConfig.model_validate(PERSONA_MINIMAL | change)
