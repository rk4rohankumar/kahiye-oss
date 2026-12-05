import json
from importlib.resources import files

import pytest

from kahiye.contracts import AgentConfig, PersonaConfig, TurnProfileRef
from kahiye.core.ids import new_id
from kahiye.tenants.starter import STARTER_LOCALES, starter_agent, starter_persona

TEXTS = json.loads((files("kahiye") / "locales" / "starter.json").read_text(encoding="utf-8"))
PSTN_C = TurnProfileRef(name="pstn_c", version=1)


@pytest.mark.parametrize("locale", sorted(STARTER_LOCALES))
def test_starter_configs_validate_for_every_starter_locale(locale):
    persona_id = new_id()
    persona = starter_persona(locale)
    agent = starter_agent(persona_id=persona_id, locale=locale, turn_profile=PSTN_C)
    texts = TEXTS["locales"][locale]

    assert PersonaConfig.model_validate(persona.model_dump(mode="json")) == persona
    assert AgentConfig.model_validate(agent.model_dump(mode="json")) == agent
    assert (persona.display_name, persona.tone, persona.languages) == (TEXTS["display_name"], TEXTS["tone"], [locale])
    assert persona.greeting_style == {locale: texts["greeting"]}
    assert persona.voice_by_language[locale].speaker == "shreya"
    assert {k: v.model_dump() for k, v in persona.honorifics.items()} == (
        {locale: texts["honorific"]} if "honorific" in texts else {}
    )
    assert agent.directions == ["inbound", "outbound"]
    assert (agent.purpose, agent.mode, agent.instructions) == ("service", "simple", TEXTS["instructions"])
    assert agent.disclosure_purpose == {locale: texts["disclosure_purpose"]}
    assert (agent.languages.default, agent.languages.allowed) == (locale, [locale])
    assert agent.languages.code_switch == texts["code_switch"]
    assert (agent.turn_profile, agent.default_persona_id) == (PSTN_C, persona_id)


def test_starter_voice_follows_the_starter_gender():
    assert (TEXTS["gender"], TEXTS["voices"]) == ("female", {"female": "shreya", "male": "advait"})
    assert "सकती हूँ" in TEXTS["tone"] and "सकता" not in TEXTS["locales"]["hi-IN"]["greeting"]
    assert "feminine" in TEXTS["tone"]


def test_unknown_starter_locale_is_refused():
    assert STARTER_LOCALES == {"hi-IN", "en-IN"}
    with pytest.raises(ValueError, match="no starter texts for ta-IN"):
        starter_persona("ta-IN")
    with pytest.raises(ValueError, match="no starter texts for ta-IN"):
        starter_agent(persona_id=new_id(), locale="ta-IN", turn_profile=PSTN_C)
