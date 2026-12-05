import json
from dataclasses import replace
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any
from uuid import UUID

from kahiye.compiler import CompileInputs, load_platform_texts
from kahiye.contracts import AgentConfig, CalleeContext, PersonaConfig, TurnProfile, TurnProfileRef
from kahiye.tenants.starter import starter_agent, starter_persona

CALL_ID = UUID("0199a6f0-0000-7000-8000-000000000020")
TENANT_ID = UUID("0199a6f0-0000-7000-8000-000000000010")
AGENT_VERSION_ID = UUID("0199a6f0-0000-7000-8000-000000000040")
PERSONA_ID = UUID("0199a6f0-0000-7000-8000-000000000001")
PERSONA_VERSION_ID = UUID("0199a6f0-0000-7000-8000-000000000050")
NOW = datetime(2026, 9, 28, 10, 0, tzinfo=UTC)
DESK = {"label": "Front desk", "e164": "+919000000005"}
SCREENER_FIELDS = [
    {"key": "reason", "type": "enum", "enum_values": ["billing", "support"], "collect_in_call": True},
    {"key": "callback_day", "type": "date", "description": "Preferred callback day", "collect_in_call": True},
]
SCREENER_FLOW = {
    "initial": "intake",
    "nodes": {
        "intake": {
            "instructions": "Ask why the caller is calling {{ tenant.brand }} today.",
            "tools": ["transfer_to_human"],
            "fields": ["reason"],
            "exits": [
                {
                    "name": "reason_known",
                    "description": "The caller said why they called",
                    "to": "details",
                    "requires_fields": ["reason"],
                },
                {"name": "leave_message", "description": "The caller wants to leave a message", "to": "take_message"},
            ],
        },
        "details": {
            "instructions": "Ask which day suits a callback.",
            "fields": ["callback_day"],
            "exits": [
                {"name": "done", "description": "The day is known", "to": "wrap", "requires_fields": ["callback_day"]}
            ],
        },
        "wrap": {"instructions": "Thank the caller and end the call.", "context_strategy": "summarize"},
    },
}


def profile(name: str) -> TurnProfile:
    return TurnProfile.model_validate(json.loads((files("kahiye") / "profiles" / f"{name}.json").read_text()))


def compile_inputs(**overrides: Any) -> CompileInputs:
    inputs = CompileInputs(
        call_id=CALL_ID,
        tenant_id=TENANT_ID,
        direction="inbound",
        is_test=False,
        agent_name="Starter agent",
        agent_version_id=AGENT_VERSION_ID,
        agent=starter_agent(
            persona_id=PERSONA_ID, locale="hi-IN", turn_profile=TurnProfileRef(name="pstn_c", version=1)
        ),
        persona_version_id=PERSONA_VERSION_ID,
        persona=starter_persona("hi-IN"),
        brand={},
        legal_name="Demo",
        constants={},
        recording_default="on",
        platform=load_platform_texts(),
        turn_profile=profile("pstn_c"),
        turn_profile_override=None,
        faults_allowed=False,
        faults=None,
        sonnet5_live_thinking="disabled",
        ready_audio={},
        now=NOW,
        agent_draft_revision=None,
        callee=CalleeContext(),
        request_variables={},
        tenant_timezone="Asia/Kolkata",
        escalation_phrases={},
    )
    return replace(inputs, **overrides)


def bilingual_persona() -> PersonaConfig:
    hi, en = starter_persona("hi-IN"), starter_persona("en-IN")
    return PersonaConfig.model_validate(
        hi.model_dump(mode="json")
        | {
            "languages": ["hi-IN", "en-IN"],
            "greeting_style": hi.greeting_style | en.greeting_style,
            "voice_by_language": {
                "hi-IN": {"speaker": "shreya", "pace": 1.0},
                "en-IN": {"speaker": "shreya", "pace": 1.1},
            },
        }
    )


def bilingual_agent(**fields: Any) -> AgentConfig:
    agent = compile_inputs().agent.model_dump(mode="json") | {
        "languages": {"default": "hi-IN", "allowed": ["hi-IN", "en-IN"], "code_switch": "hinglish"},
        "disclosure_purpose": {"hi-IN": "प्लेटफ़ॉर्म की जाँच के लिए", "en-IN": "to test the platform"},
    }
    return AgentConfig.model_validate(agent | fields)


def bilingual_inputs(**fields: Any) -> CompileInputs:
    return compile_inputs(agent=bilingual_agent(**fields), persona=bilingual_persona())


def flow_agent(**fields: Any) -> AgentConfig:
    agent = compile_inputs().agent.model_dump(mode="json") | {
        "mode": "flow",
        "flow": SCREENER_FLOW,
        "fields": SCREENER_FIELDS,
        "tools": {"builtins": {"transfer_to_human": True}},
        "transfer": {"targets": [DESK]},
    }
    return AgentConfig.model_validate(agent | fields)
