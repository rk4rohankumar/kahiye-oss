from typing import Any

import pytest
from compile_fixtures import (
    DESK,
    PERSONA_ID,
    SCREENER_FLOW,
    bilingual_agent,
    bilingual_persona,
    compile_inputs,
    flow_agent,
)

from kahiye.compiler import CheckError, CheckReport, check_agent, check_persona, load_platform_texts
from kahiye.contracts import AgentConfig, PersonaConfig, TurnProfileRef
from kahiye.tenants.starter import starter_agent, starter_persona

PLATFORM = load_platform_texts()
SLOT_NAMES = (
    "tenant.brand",
    "system.automated_notice",
    "agent.purpose_statement",
    "system.recording_notice",
    "system.human_offer",
)
SLOTS = " ".join("{{ " + slot + " }}" for slot in SLOT_NAMES)
URGENT = DESK | {"urgent": True}
WINDOW = {"days": ["mon"], "start": "09:00", "end": "18:00"}
NO_ESCALATION_TARGET = "escalation needs an urgent transfer target available 24x7"
NO_PURPOSE = "an agent that takes outbound calls needs a disclosure purpose"
MEMORY_WARNING = "identity.check none with memory.write writes memory without confirming identity"


def scope(loc: tuple, variable: str) -> CheckError:
    return CheckError(loc, f"{variable} is not available before the caller's identity is confirmed", "scope_violation")


def detector(locale: str, key: str, phrase: str) -> CheckError:
    return CheckError(
        ("fixed_texts", locale, key), f"{key} contains the detector phrase {phrase!r}", "detector_phrase_in_text"
    )


def agent_with(**fields: Any) -> AgentConfig:
    return AgentConfig.model_validate(compile_inputs().agent.model_dump(mode="json") | fields)


def persona_with(**fields: Any) -> PersonaConfig:
    return PersonaConfig.model_validate(compile_inputs().persona.model_dump(mode="json") | fields)


def flow_with(wrap: str, **fields: Any) -> AgentConfig:
    flow = SCREENER_FLOW | {"nodes": SCREENER_FLOW["nodes"] | {"wrap": {"instructions": wrap}}}
    return flow_agent(flow=flow, **fields)


def check(agent: AgentConfig, persona: PersonaConfig | None = None, **overrides: Any) -> CheckReport:
    kwargs: dict[str, Any] = {
        "agent_name": "Starter agent",
        "brand": {},
        "legal_name": "Demo",
        "constants": {},
        "escalation_phrases": {},
        "platform": PLATFORM,
    }
    return check_agent(agent, persona or compile_inputs().persona, **(kwargs | overrides))


def of_type(report: CheckReport, type_: str) -> list[CheckError]:
    return [error for error in report.errors if error.type == type_]


@pytest.mark.parametrize("locale", ["hi-IN", "en-IN"])
def test_starter_and_example_configs_pass(locale):
    persona = starter_persona(locale)
    agent = starter_agent(persona_id=PERSONA_ID, locale=locale, turn_profile=TurnProfileRef(name="pstn_c", version=1))
    assert check_persona(persona, PLATFORM, escalation_phrases={}) == CheckReport(errors=[], warnings=[])
    report = check(agent, persona)
    assert (report.errors, report.warnings, report.ok) == ([], [], True)
    assert check(bilingual_agent(), bilingual_persona()).ok


@pytest.mark.parametrize(
    "agent, persona, loc, variable",
    [
        pytest.param(
            agent_with(instructions="Greet {{ contact.name }}."),
            {},
            ("instructions",),
            "contact.name",
            id="instructions",
        ),
        pytest.param(
            agent_with(
                goals=[{"id": "plan", "text": "Confirm {{ vars.plan }}."}],
                variables=[{"key": "plan", "type": "string"}],
            ),
            {},
            ("goals", 0, "text"),
            "vars.plan",
            id="goals",
        ),
        pytest.param(
            agent_with(),
            {"greeting_style": {"hi-IN": "Namaste ({{ lookup.outcome }})"}},
            ("persona", "greeting_style", "hi-IN"),
            "lookup.outcome",
            id="greeting_style",
        ),
        pytest.param(
            agent_with(disclosure_template={"hi-IN": SLOTS + " {{ memory.digest }}"}),
            {},
            ("disclosure_template", "hi-IN"),
            "memory.digest",
            id="disclosure_template",
        ),
        pytest.param(
            agent_with(voicemail={"action": "leave_message", "text": {"hi-IN": "Plan {{ contact.attributes.plan }}"}}),
            {},
            ("voicemail", "text", "hi-IN"),
            "contact.attributes.plan",
            id="voicemail",
        ),
        pytest.param(
            flow_with("Bye {{ campaign.name }}."),
            {},
            ("flow", "nodes", "wrap", "instructions"),
            "campaign.name",
            id="pre-identity-step",
        ),
    ],
)
def test_publish_rejects_callee_scope_in_pre_identity_templates(agent, persona, loc, variable):
    report = check(agent, persona_with(**persona))
    assert (of_type(report, "scope_violation"), of_type(report, "render_failed")) == ([scope(loc, variable)], [])


def test_publish_allows_callee_scope_in_post_identity_context_and_post_identity_steps():
    context = "{{ contact.name }} {{ contact.attributes.plan }} {{ lookup.outcome }} {{ vars.plan }} {{ memory.x }}"
    plan = [{"key": "plan", "type": "string", "default": "basic"}]
    wrap = "Thank {{ contact.name }} ({{ trends.mood.last }})."
    assert check(flow_with(wrap, post_identity_context=context, variables=plan, memory={"read": True})).errors == []
    loc = ("flow", "nodes", "wrap", "instructions")
    assert check(flow_with(wrap, post_identity_context=context, variables=plan)).errors == [
        scope(loc, "contact.name"),
        scope(loc, "trends.mood.last"),
    ]


@pytest.mark.parametrize("slot", SLOT_NAMES)
def test_disclosure_template_missing_a_slot_is_rejected(slot):
    template = SLOTS.replace("{{ " + slot + " }}", "")
    assert check(agent_with(disclosure_template={"hi-IN": template})).errors == [
        CheckError(
            ("disclosure_template", "hi-IN"), f"the disclosure must keep {{{{ {slot} }}}}", "disclosure_slot_missing"
        )
    ]
    assert check(agent_with(disclosure_template={"hi-IN": SLOTS})).ok


def test_publish_rejects_a_fixed_text_containing_a_detector_phrase():
    extra = bilingual_agent(escalation={"extra_phrases": {"en-IN": ["goodbye"]}})
    assert of_type(check(extra, bilingual_persona()), "detector_phrase_in_text") == [
        detector("en-IN", "farewell", "goodbye"),
        detector("en-IN", "opt_out_confirmation", "goodbye"),
    ]
    reworded = bilingual_agent(disclosure_template={"en-IN": SLOTS + " Say stop calling to leave."})
    assert of_type(check(reworded, bilingual_persona()), "detector_phrase_in_text") == [
        detector("en-IN", "disclosure", "stop calling")
    ]
    tenant = check(bilingual_agent(), bilingual_persona(), escalation_phrases={"hi-IN": ["धन्यवाद"]})
    assert of_type(tenant, "detector_phrase_in_text") == [
        detector("hi-IN", key, "धन्यवाद") for key in ("farewell", "closing", "opt_out_confirmation")
    ]


@pytest.mark.parametrize(
    "targets", [[], [URGENT | {"hours": WINDOW}], [DESK]], ids=["no-target", "urgent-windowed", "not-urgent"]
)
def test_escalation_enabled_needs_an_urgent_24x7_target(targets):
    assert check(agent_with(escalation={"enabled": True}, transfer={"targets": targets})).errors == [
        CheckError(("escalation", "enabled"), NO_ESCALATION_TARGET, "escalation_target_missing")
    ]
    night = URGENT | {"label": "Night"}
    assert check(agent_with(escalation={"enabled": True}, transfer={"targets": [*targets, night]})).ok


def test_allowed_locale_without_a_persona_voice_is_rejected():
    assert check(bilingual_agent()).errors == [
        CheckError(("languages", "allowed", 1), "the default persona has no voice for en-IN", "locale_unvoiced")
    ]
    tamil = agent_with(
        languages={"default": "hi-IN", "allowed": ["hi-IN", "ta-IN"]}, disclosure_purpose={"hi-IN": "x", "ta-IN": "x"}
    )
    assert [(error.loc, error.type) for error in check(tamil).errors] == [
        (("languages", "allowed", 1), "locale_unsupported"),
        (("languages", "allowed", 1), "locale_unvoiced"),
    ]


def test_outbound_agent_needs_a_purpose():
    assert check(agent_with(disclosure_purpose={"hi-IN": " "})).errors == [
        CheckError(("disclosure_purpose", "hi-IN"), NO_PURPOSE, "purpose_required")
    ]
    assert check(agent_with(disclosure_purpose={"hi-IN": ""}, directions=["inbound"])).ok


def test_strict_render_failure_is_located():
    report = check(agent_with(instructions="Call {{ tenant.constants.helpline }} for help."))
    assert report.errors == [CheckError(("instructions",), "tenant.constants.helpline is undefined", "render_failed")]
    assert check(agent_with(instructions="Call {{ tenant.constants.helpline }}."), constants={"helpline": "1800"}).ok
    broken = check(agent_with(goals=[{"id": "a", "text": "{% if %}"}]))
    assert broken.errors == [CheckError(("goals", 0, "text"), "missing expression", "render_failed")]
    plan = [{"key": "plan", "type": "string"}]
    typo = check(agent_with(post_identity_context="Plan {{ vars.plna }}", variables=plan))
    assert typo.errors == [CheckError(("post_identity_context",), "vars.plna is undefined", "render_failed")]


def test_liquid_bounds_reject_at_publish():
    report = check(agent_with(instructions="{% for i in (1..2000) %}x{% endfor %}"))
    assert report.errors == [CheckError(("instructions",), "loop iteration limit reached", "render_failed")]


def test_tenant_tools_schedule_callback_and_send_link_wait_for_6():
    builtins = {"schedule_callback": True, "send_link": True}
    agent = agent_with(tools={"tenant": [PERSONA_ID], "builtins": builtins})
    assert [(error.loc, error.type) for error in check(agent).errors] == [
        (("tools", "tenant"), "not_until_6"),
        (("tools", "builtins", "schedule_callback"), "not_until_6"),
        (("tools", "builtins", "send_link"), "not_until_6"),
    ]


def test_identity_none_with_memory_write_warns():
    report = check(agent_with(identity={"check": "none"}, memory={"write": True}))
    assert (report.ok, report.warnings) == (True, [MEMORY_WARNING])
    assert check(agent_with(memory={"write": True})).warnings == []


def test_checks_report_in_order():
    agent = agent_with(
        instructions="{{ vars.x }} {{ nope }}",
        disclosure_template={"hi-IN": "{{ tenant.brand }}"},
        escalation={"enabled": True},
        disclosure_purpose={"hi-IN": ""},
        tools={"builtins": {"send_link": True}},
    )
    assert [error.type for error in check(agent).errors] == [
        "render_failed",
        "scope_violation",
        "scope_violation",
        *["disclosure_slot_missing"] * 4,
        "escalation_target_missing",
        "purpose_required",
        "not_until_6",
    ]


def test_check_persona_names_unsupported_locales_and_greeting_scope():
    persona = persona_with(
        languages=["hi-IN", "ta-IN"],
        voice_by_language={"hi-IN": {"speaker": "shreya"}, "ta-IN": {"speaker": "shreya"}},
        greeting_style={"hi-IN": "Namaste {{ contact.name }}", "ta-IN": "Vanakkam {{ callee.first_name }}"},
    )
    assert check_persona(persona, PLATFORM, escalation_phrases={}).errors == [
        CheckError(("languages", 1), "locale ta-IN has no platform texts", "locale_unsupported"),
        scope(("greeting_style", "hi-IN"), "contact.name"),
    ]
    assert check_persona(
        persona_with(greeting_style={"hi-IN": "{% if %}"}), PLATFORM, escalation_phrases={}
    ).errors == [CheckError(("greeting_style", "hi-IN"), "missing expression", "render_failed")]


def test_persona_greeting_with_a_detector_phrase_is_rejected():
    persona = persona_with(greeting_style={"hi-IN": "Namaste! Call mat karo bolkar opt out kijiye."})
    assert check_persona(persona, PLATFORM, escalation_phrases={}).errors == [
        CheckError(
            ("greeting_style", "hi-IN"),
            "greeting_style contains the detector phrase 'call mat karo'",
            "detector_phrase_in_text",
        )
    ]
    tenant = persona_with(greeting_style={"hi-IN": "Namaste, giraa gaye to batayein."})
    assert [e.type for e in check_persona(tenant, PLATFORM, escalation_phrases={"hi-IN": ["giraa gaye"]}).errors] == [
        "detector_phrase_in_text"
    ]
