import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from kahiye.compiler.render import render
from kahiye.compiler.texts import PlatformTexts
from kahiye.contracts import AgentConfig, FixedTextKey, Locale, PersonaConfig, Voice

PRERENDER_KINDS: dict[FixedTextKey, str] = {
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
CACHED_KEYS: frozenset[FixedTextKey] = frozenset(PRERENDER_KINDS)


@dataclass(frozen=True)
class TextInputs:
    agent: AgentConfig
    agent_name: str
    persona: PersonaConfig
    brand: Mapping[Locale, str]
    legal_name: str
    constants: Mapping[str, str | int | float | bool]
    recording: bool
    human_offer: bool
    system: Mapping[str, str] = field(default_factory=dict)
    callee_first_name: str = ""


def effective_recording(agent: AgentConfig, recording_default: Literal["on", "off"]) -> bool:
    return (recording_default if agent.recording == "tenant_default" else agent.recording) == "on"


def tenant_brand(brand: Mapping[Locale, str], legal_name: str, locale: Locale) -> str:
    return brand.get(locale) or legal_name


def disclosure_template(inputs: TextInputs, platform: PlatformTexts, locale: Locale) -> str:
    return inputs.agent.disclosure_template.get(locale) or platform.locales[locale].disclosure


def disclosure_template_version(template: str) -> str:
    return "sha256:" + hashlib.sha256(template.encode()).hexdigest()


def fixed_text_cache_key(text: str, locale: Locale, voice: Voice) -> str:
    payload = {"text": text, "locale": locale, "voice": voice.model_dump(mode="json")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def text_namespace(inputs: TextInputs, platform: PlatformTexts, locale: Locale) -> dict[str, Any]:
    texts, honorific = platform.locales[locale], inputs.persona.honorifics.get(locale)
    return {
        "agent": {"name": inputs.agent_name, "purpose_statement": inputs.agent.disclosure_purpose.get(locale, "")},
        "tenant": {"brand": tenant_brand(inputs.brand, inputs.legal_name, locale), "constants": dict(inputs.constants)},
        "persona": {"name": inputs.persona.display_name, "tone": inputs.persona.tone},
        "system": dict(inputs.system)
        | {
            "locale": locale,
            "automated_notice": texts.automated_notice,
            "recording_notice": texts.recording_notice if inputs.recording else "",
            "human_offer": texts.human_offer if inputs.human_offer else "",
        },
        "callee": {
            "first_name": inputs.callee_first_name,
            "honorific": honorific.text if honorific and inputs.callee_first_name else "",
        },
    }


def spoken(text: str) -> str:
    return " ".join(text.split())


def fixed_text_templates(inputs: TextInputs, platform: PlatformTexts, locale: Locale) -> dict[FixedTextKey, str]:
    texts = platform.locales[locale]
    return {
        "disclosure": disclosure_template(inputs, platform, locale),
        "greeting": inputs.persona.greeting_style.get(locale, ""),
        "silence_probe": texts.silence_probe,
        "tool_wait_filler": texts.tool_wait_filler,
        "ttft_filler": texts.ttft_filler,
        "farewell": texts.farewell,
        "wrap_up": texts.wrap_up,
        "voicemail": inputs.agent.voicemail.text.get(locale) or texts.voicemail,
        "apology": texts.apology,
        "closing": texts.closing,
        "transfer_line": texts.transfer_line,
        "escalation_handoff": texts.escalation_handoff,
        "escalation_alerted": texts.escalation_alerted,
        "recording_stopped": texts.recording_stopped,
        "opt_out_confirmation": texts.opt_out_confirmation,
        "take_message_prompt": texts.take_message_prompt,
    }


def render_fixed_texts(
    inputs: TextInputs, platform: PlatformTexts, locale: Locale, *, strict: bool = False
) -> dict[FixedTextKey, str]:
    namespace = text_namespace(inputs, platform, locale)
    templates = fixed_text_templates(inputs, platform, locale).items()
    return {key: spoken(render(template, namespace, strict=strict)) for key, template in templates}
