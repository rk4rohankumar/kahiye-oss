import hashlib
import json
import re
from dataclasses import replace
from typing import get_args
from uuid import UUID

import pytest

from kahiye.compiler import (
    CACHED_KEYS,
    PRERENDER_KINDS,
    RenderError,
    TextInputs,
    disclosure_template,
    disclosure_template_version,
    effective_recording,
    fixed_text_cache_key,
    load_platform_texts,
    render_fixed_texts,
    tenant_brand,
)
from kahiye.contracts import FixedTextKey, TurnProfileRef, Voice
from kahiye.tenants.starter import starter_agent, starter_persona

PLATFORM = load_platform_texts()
HI_DISCLOSURE = "नमस्ते, मैं Sahayak, Demo की डिजिटल सहायक। यह कॉल प्लेटफ़ॉर्म की जाँच के लिए है। कॉल रिकॉर्ड हो रही है।"
EN_DISCLOSURE = "Hi, I'm Sahayak, Demo's digital assistant. This call is to test the platform. It is recorded."


def text_inputs(locale: str = "hi-IN", **overrides: object) -> TextInputs:
    agent = starter_agent(persona_id=UUID(int=1), locale=locale, turn_profile=TurnProfileRef(name="pstn_c", version=1))
    inputs = TextInputs(
        agent=agent,
        agent_name="Starter agent",
        persona=starter_persona(locale),
        brand={},
        legal_name="Demo",
        constants={},
        recording=True,
        human_offer=False,
    )
    return replace(inputs, **overrides)


@pytest.mark.parametrize(
    "locale, expected", [("hi-IN", HI_DISCLOSURE), ("en-IN", EN_DISCLOSURE)], ids=["hi-IN", "en-IN"]
)
def test_starter_disclosure_renders_the_platform_template(locale, expected):
    texts = render_fixed_texts(text_inputs(locale), PLATFORM, locale, strict=True)
    assert texts["disclosure"] == expected
    assert texts["greeting"] == starter_persona(locale).greeting_style[locale]


@pytest.mark.parametrize("locale", ["hi-IN", "en-IN"])
def test_recording_notice_renders_exactly_when_recording_is_on(locale):
    notice = PLATFORM.locales[locale].recording_notice
    assert notice in render_fixed_texts(text_inputs(locale), PLATFORM, locale)["disclosure"]
    assert notice not in render_fixed_texts(text_inputs(locale, recording=False), PLATFORM, locale)["disclosure"]


def test_human_offer_is_empty_without_a_transfer_target():
    offer = PLATFORM.locales["hi-IN"].human_offer
    assert offer not in render_fixed_texts(text_inputs(), PLATFORM, "hi-IN")["disclosure"]
    offered = render_fixed_texts(text_inputs(human_offer=True), PLATFORM, "hi-IN")["disclosure"]
    assert offered.endswith(offer)


def test_brand_falls_back_to_legal_name():
    assert tenant_brand({}, "Demo", "hi-IN") == "Demo"
    assert tenant_brand({"en-IN": "Sahayak Care"}, "Demo", "hi-IN") == "Demo"
    assert tenant_brand({"en-IN": "Sahayak Care"}, "Demo", "en-IN") == "Sahayak Care"
    disclosure = render_fixed_texts(text_inputs("en-IN", brand={"en-IN": "Sahayak Care"}), PLATFORM, "en-IN")
    assert "Sahayak Care's digital assistant." in disclosure["disclosure"]


def test_tenant_values_are_inserted_as_data():
    brand = "{{ x }} {% if %}"
    texts = render_fixed_texts(text_inputs("en-IN", brand={"en-IN": brand}), PLATFORM, "en-IN", strict=True)
    assert f"{brand}'s digital assistant." in texts["disclosure"]


def test_agent_disclosure_template_rewords_the_platform_one():
    template = "{{ tenant.brand }}: {{ system.automated_notice }}, {{ agent.purpose_statement }}. "
    template += "{{ system.recording_notice }} {{ system.human_offer }}"
    inputs = text_inputs("en-IN")
    inputs = replace(inputs, agent=inputs.agent.model_copy(update={"disclosure_template": {"en-IN": template}}))
    assert disclosure_template(inputs, PLATFORM, "en-IN") == template
    assert disclosure_template(text_inputs("en-IN"), PLATFORM, "en-IN") == PLATFORM.locales["en-IN"].disclosure
    assert render_fixed_texts(inputs, PLATFORM, "en-IN", strict=True)["disclosure"] == (
        "Demo: digital assistant, to test the platform. It is recorded."
    )


@pytest.mark.parametrize("locale", ["hi-IN", "en-IN"])
def test_rendered_texts_have_no_doubled_spaces(locale):
    texts = render_fixed_texts(text_inputs(locale, recording=False), PLATFORM, locale, strict=True)
    assert set(texts) == set(get_args(FixedTextKey))
    for key, text in texts.items():
        assert text and "  " not in text and text == text.strip(), key


def test_greeting_templates_render_strictly_in_tests_and_leniently_at_runtime():
    greeting = {"hi-IN": "Namaste {{ callee.nickname }}!"}
    persona = starter_persona("hi-IN").model_copy(update={"greeting_style": greeting})
    inputs = text_inputs(persona=persona)
    with pytest.raises(RenderError, match="callee.nickname is undefined"):
        render_fixed_texts(inputs, PLATFORM, "hi-IN", strict=True)
    assert render_fixed_texts(inputs, PLATFORM, "hi-IN")["greeting"] == "Namaste !"


def test_prerender_kinds_map_tool_wait_filler_to_tool_filler():
    assert PRERENDER_KINDS == {
        "disclosure": "disclosure",
        "greeting": "greeting",
        "apology": "apology",
        "closing": "closing",
        "tool_wait_filler": "tool_filler",
        "ttft_filler": "ttft_filler",
        "recording_stopped": "recording_stopped",
        "escalation_handoff": "escalation_handoff",
        "escalation_alerted": "escalation_alerted",
    }
    assert set(PRERENDER_KINDS) == CACHED_KEYS


def test_cache_key_is_stable_and_voice_sensitive():
    voice = Voice(speaker="shubh", pace=1.0)
    key = fixed_text_cache_key("नमस्ते", "hi-IN", voice)
    payload = {"text": "नमस्ते", "locale": "hi-IN", "voice": voice.model_dump(mode="json")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert re.fullmatch(r"[0-9a-f]{64}", key)
    assert key == hashlib.sha256(canonical).hexdigest() == fixed_text_cache_key("नमस्ते", "hi-IN", voice)
    assert fixed_text_cache_key("नमस्ते", "hi-IN", Voice(speaker="shubh", pace=1.1)) != key
    assert fixed_text_cache_key("नमस्ते", "hi-IN", Voice(speaker="shubh", pace=1.0, temperature=0.6)) != key
    assert fixed_text_cache_key("नमस्ते", "en-IN", voice) != key
    assert fixed_text_cache_key("नमस्ते!", "hi-IN", voice) != key


def test_disclosure_template_version_hashes_the_template_source():
    template = PLATFORM.locales["hi-IN"].disclosure
    version = disclosure_template_version(template)
    assert version == "sha256:" + hashlib.sha256(template.encode()).hexdigest()
    assert disclosure_template_version(template + " ") != version


@pytest.mark.parametrize(
    "agent_recording, tenant_default, expected",
    [
        ("tenant_default", "on", True),
        ("tenant_default", "off", False),
        ("on", "off", True),
        ("off", "on", False),
    ],
)
def test_effective_recording_resolves_tenant_default(agent_recording, tenant_default, expected):
    agent = text_inputs().agent.model_copy(update={"recording": agent_recording})
    assert effective_recording(agent, tenant_default) is expected


@pytest.mark.parametrize(
    "locale, expected",
    [
        ("hi-IN", "नमस्ते, मैं Sahayak, Demo की डिजिटल सहायक। कॉल रिकॉर्ड हो रही है।"),
        ("en-IN", "Hi, I'm Sahayak, Demo's digital assistant. It is recorded."),
    ],
    ids=["hi-IN", "en-IN"],
)
def test_purpose_sentence_renders_only_when_the_purpose_is_set(locale, expected):
    inputs = text_inputs(locale)
    inputs = replace(inputs, agent=inputs.agent.model_copy(update={"disclosure_purpose": {locale: ""}}))
    assert render_fixed_texts(inputs, PLATFORM, locale, strict=True)["disclosure"] == expected
