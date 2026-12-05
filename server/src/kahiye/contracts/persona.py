from typing import Literal, Self

from pydantic import Field, model_validator

from kahiye.contracts.common import Contract, Locale, require_unique


class Honorific(Contract):
    position: Literal["prefix", "suffix"]
    text: str


class Voice(Contract):
    provider: Literal["sarvam"] = "sarvam"
    model: Literal["bulbul:v3"] = "bulbul:v3"
    speaker: str = Field(min_length=1)
    pace: float | None = Field(default=None, ge=0.5, le=2.0)
    temperature: float | None = Field(default=None, ge=0.01, le=1.0)


class FallbackVoice(Contract):
    provider: Literal["elevenlabs"] = "elevenlabs"
    model: Literal["eleven_flash_v2_5"] = "eleven_flash_v2_5"
    voice_id: str
    stability: float = Field(default=0.75, ge=0.75, le=1.0)
    style: float = Field(default=0.0, ge=0, le=0)


class PersonaConfig(Contract):
    schema_version: Literal[1] = 1
    display_name: str = Field(min_length=1)
    tone: str
    greeting_style: dict[Locale, str] = {}
    languages: list[Locale] = Field(min_length=1)
    address_style: Literal["formal", "informal", "first_name", "title_surname"]
    honorifics: dict[Locale, Honorific] = {}
    voice_by_language: dict[Locale, Voice]
    fallback_voice: FallbackVoice | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        require_unique(self.languages, "languages")
        if missing := sorted(set(self.languages) - self.voice_by_language.keys()):
            raise ValueError(f"voice_by_language is missing {', '.join(missing)}")
        return self
