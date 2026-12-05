from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from kahiye.compiler.fixed_texts import TextInputs, render_fixed_texts, text_namespace
from kahiye.compiler.nodes import identity_check
from kahiye.compiler.phrases import find_phrase
from kahiye.compiler.render import RenderError, render, template_paths
from kahiye.compiler.texts import PlatformTexts
from kahiye.compiler.variables import CALLEE_ROOTS, PRE_IDENTITY_ROOTS, out_of_scope, system_vars
from kahiye.contracts import AgentConfig, Locale, PersonaConfig

DISCLOSURE_SLOTS = (
    "tenant.brand",
    "system.automated_notice",
    "agent.purpose_statement",
    "system.recording_notice",
    "system.human_offer",
)
SAMPLE_NOW = datetime(2026, 1, 1, tzinfo=UTC)
SAMPLE_VALUES: dict[str, Any] = {"string": "", "number": 0, "boolean": False}
SCOPE_MESSAGE = "{} is not available before the caller's identity is confirmed"
SLOT_MESSAGE = "the disclosure must keep {{{{ {} }}}}"
MEMORY_WARNING = "identity.check none with memory.write writes memory without confirming identity"
Loc = tuple[str | int, ...]
Scope = Literal["pre_identity", "callee"]


@dataclass(frozen=True)
class CheckError:
    loc: Loc
    msg: str
    type: str


@dataclass(frozen=True)
class CheckReport:
    errors: list[CheckError]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


class _Anything(dict[str, Any]):
    def __missing__(self, key: str) -> "_Anything":
        return _Anything()


def _rendered(loc: Loc, template: str, namespaces: Sequence[Mapping[str, Any]]) -> list[CheckError]:
    for namespace in namespaces:
        try:
            render(template, namespace, strict=True)
        except RenderError as err:
            return [CheckError(loc, str(err), "render_failed")]
    return []


def _scoped(loc: Loc, template: str, scope: Scope) -> list[CheckError]:
    try:
        paths = template_paths(template)
    except RenderError:
        return []
    return [CheckError(loc, SCOPE_MESSAGE.format(path), "scope_violation") for path in out_of_scope(paths, scope)]


def _detector_phrases(
    platform: PlatformTexts, locale: Locale, escalation_phrases: Mapping[Locale, Sequence[str]]
) -> list[str]:
    phrases = platform.locales[locale].phrases
    return [*phrases.opt_out, *phrases.escalation, *phrases.decline_recording, *escalation_phrases.get(locale, ())]


def check_persona(
    persona: PersonaConfig, platform: PlatformTexts, *, escalation_phrases: Mapping[Locale, Sequence[str]]
) -> CheckReport:
    errors = [
        CheckError(("languages", index), f"locale {locale} has no platform texts", "locale_unsupported")
        for index, locale in enumerate(persona.languages)
        if locale not in platform.locales
    ]
    sample = {root: _Anything() for root in (*PRE_IDENTITY_ROOTS, *CALLEE_ROOTS)} | {
        "persona": {"name": persona.display_name, "tone": persona.tone},
        "callee": {"first_name": "", "honorific": ""},
    }
    greetings = [(("greeting_style", locale), greeting) for locale, greeting in persona.greeting_style.items()]
    errors += [error for loc, greeting in greetings for error in _rendered(loc, greeting, [sample])]
    errors += [error for loc, greeting in greetings for error in _scoped(loc, greeting, "pre_identity")]
    for (_, locale), greeting in greetings:
        if locale not in platform.locales:
            continue
        try:
            text = render(greeting, sample, strict=True)
        except RenderError:
            continue
        if phrase := find_phrase(text, _detector_phrases(platform, locale, escalation_phrases), locale):
            message = f"greeting_style contains the detector phrase {phrase!r}"
            errors.append(CheckError(("greeting_style", locale), message, "detector_phrase_in_text"))
    return CheckReport(errors=errors, warnings=[])


def check_agent(
    agent: AgentConfig,
    persona: PersonaConfig,
    *,
    agent_name: str,
    brand: Mapping[Locale, str],
    legal_name: str,
    constants: Mapping[str, str | int | float | bool],
    escalation_phrases: Mapping[Locale, Sequence[str]],
    platform: PlatformTexts,
) -> CheckReport:
    locales = [locale for locale in agent.languages.allowed if locale in platform.locales]
    base = TextInputs(
        agent=agent,
        agent_name=agent_name,
        persona=persona,
        brand=brand,
        legal_name=legal_name,
        constants=constants,
        recording=True,
        human_offer=True,
    )
    inputs = {
        locale: replace(base, system=system_vars(SAMPLE_NOW, ZoneInfo("UTC"), "inbound", locale)) for locale in locales
    }
    variables = {v.key: SAMPLE_VALUES[v.type] if v.default is None else v.default for v in agent.variables}
    samples = {
        locale: text_namespace(inputs[locale], platform, locale)
        | {
            "contact": {"name": "", "external_id": "", "language": locale, "attributes": _Anything()},
            "lookup": _Anything(),
            "vars": variables,
            "memory": _Anything(),
            "trends": _Anything(),
            "campaign": _Anything(),
        }
        for locale in locales
    }
    steps: Scope = "callee" if identity_check(agent) == "name_confirm" else "pre_identity"
    every = list(samples.values())

    def one(locale: Locale) -> Sequence[Mapping[str, Any]]:
        return [samples[locale]] if locale in samples else []

    templates: list[tuple[Loc, str, Scope, Sequence[Mapping[str, Any]]]] = [
        (("instructions",), agent.instructions, "pre_identity", every),
        *((("goals", index, "text"), goal.text, "pre_identity", every) for index, goal in enumerate(agent.goals)),
        *(
            (("persona", "greeting_style", locale), text, "pre_identity", one(locale))
            for locale, text in persona.greeting_style.items()
        ),
        *(
            (("disclosure_template", locale), text, "pre_identity", one(locale))
            for locale, text in agent.disclosure_template.items()
        ),
        *(
            (("voicemail", "text", locale), text, "pre_identity", one(locale))
            for locale, text in agent.voicemail.text.items()
        ),
        (("post_identity_context",), agent.post_identity_context, "callee", every),
        *(
            (("flow", "nodes", step_id, "instructions"), step.instructions, steps, every)
            for step_id, step in (agent.flow.nodes.items() if agent.flow else ())
        ),
    ]
    errors = [error for loc, text, _, namespaces in templates for error in _rendered(loc, text, namespaces)]
    errors += [error for loc, text, scope, _ in templates for error in _scoped(loc, text, scope)]
    for locale, template in agent.disclosure_template.items():
        try:
            paths = set(template_paths(template))
        except RenderError:
            continue
        loc, missing = ("disclosure_template", locale), [slot for slot in DISCLOSURE_SLOTS if slot not in paths]
        errors += [CheckError(loc, SLOT_MESSAGE.format(slot), "disclosure_slot_missing") for slot in missing]
    phrases = [
        phrase
        for locale in locales
        for phrase in (
            *_detector_phrases(platform, locale, escalation_phrases),
            *agent.escalation.extra_phrases.get(locale, ()),
        )
    ]
    for locale in locales:
        try:
            texts = render_fixed_texts(inputs[locale], platform, locale)
        except RenderError:
            continue
        for key, text in texts.items():
            if phrase := find_phrase(text, phrases, locale):
                message = f"{key} contains the detector phrase {phrase!r}"
                errors.append(CheckError(("fixed_texts", locale, key), message, "detector_phrase_in_text"))
    if agent.escalation.enabled and not any(t.urgent and t.hours == "24x7" for t in agent.transfer.targets):
        message = "escalation needs an urgent transfer target available 24x7"
        errors.append(CheckError(("escalation", "enabled"), message, "escalation_target_missing"))
    for index, locale in enumerate(agent.languages.allowed):
        loc = ("languages", "allowed", index)
        if locale not in platform.locales:
            errors.append(CheckError(loc, f"locale {locale} has no platform texts", "locale_unsupported"))
        if locale not in persona.voice_by_language:
            errors.append(CheckError(loc, f"the default persona has no voice for {locale}", "locale_unvoiced"))
    if "outbound" in agent.directions:
        message = "an agent that takes outbound calls needs a disclosure purpose"
        errors += [
            CheckError(("disclosure_purpose", locale), message, "purpose_required")
            for locale in agent.languages.allowed
            if not agent.disclosure_purpose.get(locale, "").strip()
        ]
    later: list[Loc] = [("tools", "tenant")] if agent.tools.tenant else []
    for name in ("schedule_callback", "send_link"):
        if getattr(agent.tools.builtins, name):
            later.append(("tools", "builtins", name))
    errors += [CheckError(loc, f"{loc[-1]} is not available yet", "not_until_6") for loc in later]
    warnings = [MEMORY_WARNING] if agent.identity.check == "none" and agent.memory.write else []
    return CheckReport(errors=errors, warnings=warnings)
