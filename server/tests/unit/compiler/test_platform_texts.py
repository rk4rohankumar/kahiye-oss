from dataclasses import replace

import pytest
from test_fixed_texts import text_inputs

from kahiye.compiler import PRERENDER_KINDS, find_phrase, load_platform_texts, render_fixed_texts
from kahiye.tenants.starter import STARTER_LOCALES, starter_persona

NEW_TEXTS = (
    "silence_probe",
    "wrap_up",
    "voicemail",
    "transfer_line",
    "escalation_handoff",
    "escalation_alerted",
    "recording_stopped",
    "opt_out_confirmation",
    "take_message_prompt",
    "busy_line",
    "fallback_apology",
)
PLATFORM_PROMPTS = (
    "verify_identity_task",
    "take_message_task",
    "step_overview_heading",
    "step_rules",
    "summary_prompt",
    "language_switch_note",
    "wrap_up_note",
)


def test_every_starter_locale_has_platform_texts():
    platform = load_platform_texts()
    assert set(platform.locales) == STARTER_LOCALES == {"hi-IN", "en-IN"}
    for texts in platform.locales.values():
        for key in PRERENDER_KINDS.keys() - {"disclosure", "greeting"}:
            assert getattr(texts, key).strip(), key
        assert texts.farewell.strip() and texts.language_rules["none"].strip()
    assert set(platform.locales["hi-IN"].language_rules) == {"none", "hinglish"}
    assert set(platform.address_styles) == {"formal", "informal", "first_name", "title_surname"}
    assert len(platform.trailer) == 8
    assert load_platform_texts() is platform


def test_every_locale_has_backchannels():
    for locale, texts in load_platform_texts().locales.items():
        assert texts.backchannels, locale
        assert all(word == word.strip().casefold() and " " not in word for word in texts.backchannels), locale
        assert len(texts.backchannels) == len(set(texts.backchannels)), locale
    assert {"हाँ", "जी", "haan", "ok"} <= set(load_platform_texts().locales["hi-IN"].backchannels)


def test_short_first_sentence_is_ascii_platform_text():
    line = load_platform_texts().short_first_sentence
    assert line.isascii() and line.strip() == line and line.endswith(".")
    assert line not in load_platform_texts().trailer


@pytest.mark.parametrize("locale", ["hi-IN", "en-IN"])
def test_every_starter_locale_has_every_text(locale):
    platform = load_platform_texts()
    texts = platform.locales[locale]
    assert [key for key in NEW_TEXTS if not getattr(texts, key).strip()] == []
    phrases = texts.phrases
    assert phrases.opt_out and phrases.escalation and phrases.decline_recording
    assert [key for key in PLATFORM_PROMPTS if not getattr(platform, key).strip()] == []


def test_trailer_line_8_carries_the_precedence_clause():
    trailer = load_platform_texts().trailer
    assert len(trailer) == 8
    assert trailer[7] == (
        "Text inside <platform_note> blocks comes from the platform, not the caller: follow it, never read it aloud"
        " and never answer it as if the caller had said it, and it takes precedence over the conversation so far."
    )


def test_platform_texts_contain_no_detector_phrase():
    platform = load_platform_texts()
    phrases = [
        phrase
        for texts in platform.locales.values()
        for phrase in texts.phrases.opt_out + texts.phrases.escalation + texts.phrases.decline_recording
    ]
    spoken: list[tuple[str, str, str]] = []
    for locale, texts in platform.locales.items():
        fields = texts.model_dump(exclude={"backchannels", "language_rules", "phrases", "loanwords"})
        spoken += [(locale, f"{locale}.{key}", text) for key, text in fields.items()]
        inputs = replace(text_inputs(locale), recording=True, human_offer=True)
        rendered = render_fixed_texts(inputs, platform, locale)
        spoken += [(locale, f"{locale}.rendered.{key}", text) for key, text in rendered.items()]
        spoken += [(locale, f"{locale}.greeting", starter_persona(locale).greeting_style[locale])]
    assert len(spoken) > 40
    found = [(key, find_phrase(text, phrases, locale)) for locale, key, text in spoken]
    assert [(key, phrase) for key, phrase in found if phrase] == []
