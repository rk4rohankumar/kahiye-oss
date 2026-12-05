import json
from importlib.resources import files
from typing import Any
from uuid import UUID

from kahiye.contracts import AgentConfig, Languages, Locale, PersonaConfig, TurnProfileRef, Voice
from kahiye.contracts.persona import Honorific

STARTER_SLUG = "starter"
TEXTS: dict[str, Any] = json.loads((files("kahiye") / "locales" / "starter.json").read_text(encoding="utf-8"))
STARTER_LOCALES: frozenset[str] = frozenset(TEXTS["locales"])


def _texts(locale: Locale) -> dict[str, Any]:
    if locale not in STARTER_LOCALES:
        raise ValueError(f"no starter texts for {locale}")
    return TEXTS["locales"][locale]


def starter_persona(locale: Locale) -> PersonaConfig:
    texts = _texts(locale)
    return PersonaConfig(
        display_name=TEXTS["display_name"],
        tone=TEXTS["tone"],
        greeting_style={locale: texts["greeting"]},
        languages=[locale],
        address_style="formal",
        honorifics={locale: Honorific.model_validate(texts["honorific"])} if "honorific" in texts else {},
        voice_by_language={locale: Voice(speaker=TEXTS["voices"][TEXTS["gender"]], pace=1.0)},
    )


def starter_agent(*, persona_id: UUID, locale: Locale, turn_profile: TurnProfileRef) -> AgentConfig:
    texts = _texts(locale)
    return AgentConfig(
        purpose="service",
        disclosure_purpose={locale: texts["disclosure_purpose"]},
        directions=["inbound", "outbound"],
        mode="simple",
        languages=Languages(default=locale, allowed=[locale], code_switch=texts["code_switch"]),
        instructions=TEXTS["instructions"],
        turn_profile=turn_profile,
        default_persona_id=persona_id,
    )
