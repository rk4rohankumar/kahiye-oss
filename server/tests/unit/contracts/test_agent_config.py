import pytest
from fixtures import AGENT_FULL, AGENT_MINIMAL, PERSONA_FULL
from pydantic import ValidationError

from kahiye.contracts import AgentConfig, PersonaConfig
from kahiye.contracts.agent import AgentLlm, VariableDef
from kahiye.contracts.common import SONNET

FLOW = AGENT_FULL["flow"]
INTAKE = FLOW["nodes"]["intake"]
REASON = AGENT_FULL["fields"][0]


def agent(**changes) -> dict:
    return AGENT_MINIMAL | changes


def flow_agent(**changes) -> dict:
    return AGENT_FULL | {"flow": FLOW | changes}


def intake(**changes) -> dict:
    return flow_agent(nodes=FLOW["nodes"] | {"intake": INTAKE | changes})


def full(**changes) -> dict:
    return AGENT_FULL | changes


def test_agent_defaults_match_the_spec():
    agent_config = AgentConfig.model_validate(AGENT_MINIMAL)
    assert agent_config.model_dump(mode="json", exclude=set(AGENT_MINIMAL)) == {
        "schema_version": 1,
        "post_identity_context": "",
        "variables": [],
        "disclosure_template": {},
        "goals": [],
        "flow": None,
        "tools": {
            "tenant": [],
            "builtins": {
                "transfer_to_human": False,
                "switch_language": False,
                "schedule_callback": False,
                "send_link": False,
            },
        },
        "send_link_templates": [],
        "fields": [],
        "outcomes": [],
        "opening": {"mode": None, "wait_s": None},
        "identity": {"check": None, "on_denied": "end_call"},
        "recording": "tenant_default",
        "memory": {"read": False, "write": False},
        "voicemail": {"action": "hangup", "text": {}},
        "transfer": {"targets": []},
        "escalation": {"enabled": False, "warm_transfer": True, "notify_sms": False, "extra_phrases": {}},
        "limits": {"max_duration_s": 600, "silence_probe_s": 8, "max_probes": 2},
        "llm": {"model": "claude-haiku-4-5", "max_tokens": 200, "temperature": None, "effort": None},
        "stt": {"prompt": ""},
        "turn_profile": None,
    }
    assert agent_config.languages.code_switch == "none"
    assert AgentConfig.model_validate(agent(goals=[{"id": "greet", "text": "Greet"}])).goals[0].required is True


def test_minimal_and_full_agent_round_trip():
    for payload in (AGENT_MINIMAL, AGENT_FULL):
        agent_config = AgentConfig.model_validate(payload)
        assert AgentConfig.model_validate(agent_config.model_dump(mode="json")) == agent_config
        assert AgentConfig.model_validate_json(agent_config.model_dump_json()) == agent_config
    assert AgentConfig.model_validate(AGENT_FULL).model_dump(mode="json") == AGENT_FULL


def test_agent_schema_version_2_is_refused():
    with pytest.raises(ValidationError, match="Input should be 1"):
        AgentConfig.model_validate(agent(schema_version=2))


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param(
            agent(languages={"default": "hi-IN", "allowed": ["en-IN"]}),
            "default locale hi-IN is not allowed",
            id="default-not-allowed",
        ),
        pytest.param(
            agent(languages={"default": "en-IN", "allowed": ["en-IN", "en-IN"]}),
            "duplicate allowed locales: en-IN",
            id="duplicate-allowed",
        ),
        pytest.param(
            agent(languages={"default": "en-IN", "allowed": ["en-IN", "hi-IN"]}),
            "disclosure_purpose is missing hi-IN",
            id="disclosure-purpose-missing-locale",
        ),
        pytest.param(
            agent(flow={"initial": "start", "nodes": {"start": {"instructions": "Help."}}}),
            "flow must be set exactly when mode is flow",
            id="flow-in-simple-mode",
        ),
        pytest.param(agent(mode="flow"), "flow must be set exactly when mode is flow", id="flow-mode-without-flow"),
        pytest.param(flow_agent(initial="missing"), "initial step missing is not a step", id="unknown-initial"),
        pytest.param(
            intake(exits=[{"name": "done", "description": "Done", "to": "nowhere"}]),
            "exit done of step intake goes to unknown step nowhere",
            id="exit-to-unknown-step",
        ),
        pytest.param(
            intake(
                exits=[
                    {"name": "done", "description": "A", "to": "wrap"},
                    {"name": "done", "description": "B", "to": "wrap"},
                ]
            ),
            "duplicate exit names in step intake: done",
            id="duplicate-exit-names",
        ),
        pytest.param(
            flow_agent(initial="main", nodes={"main": {"instructions": "Help."}}),
            "reserved step ids: main",
            id="reserved-step-main",
        ),
        pytest.param(intake(fields=["unknown"]), "flow uses undeclared fields: unknown", id="undeclared-step-field"),
        pytest.param(
            intake(exits=[{"name": "done", "description": "Done", "to": "wrap", "requires_fields": ["unknown"]}]),
            "flow uses undeclared fields: unknown",
            id="undeclared-requires-field",
        ),
        pytest.param(
            full(fields=[REASON | {"enum_values": []}]),
            "enum_values must be set exactly when type is enum",
            id="enum-without-values",
        ),
        pytest.param(
            full(fields=[REASON | {"type": "string"}]),
            "enum_values must be set exactly when type is enum",
            id="values-on-non-enum",
        ),
        pytest.param(full(fields=[REASON, REASON]), "duplicate field keys: reason", id="duplicate-field-key"),
        pytest.param(
            agent(fields=[{"key": "message", "type": "string"}]),
            "field key message is reserved",
            id="field-key-message",
        ),
        pytest.param(
            agent(variables=[{"key": "_x", "type": "string"}]),
            "String should match pattern",
            id="variable-key-underscore",
        ),
        pytest.param(
            agent(variables=[{"key": "x", "type": "string"}, {"key": "x", "type": "number"}]),
            "duplicate variable keys: x",
            id="duplicate-variable-key",
        ),
        pytest.param(
            agent(goals=[{"id": "g", "text": "A"}, {"id": "g", "text": "B"}]),
            "duplicate goal ids: g",
            id="duplicate-goal",
        ),
        pytest.param(
            agent(outcomes=[{"key": "done"}, {"key": "done"}]), "duplicate outcome keys: done", id="duplicate-outcome"
        ),
        pytest.param(
            full(send_link_templates=AGENT_FULL["send_link_templates"] * 2),
            "duplicate send_link_template keys: brochure",
            id="duplicate-send-link-template",
        ),
        pytest.param(
            agent(llm={"model": "claude-haiku-4-5", "effort": "low"}),
            "claude-haiku-4-5 does not accept effort",
            id="haiku-with-effort",
        ),
        pytest.param(
            agent(llm={"model": "claude-sonnet-5", "temperature": 0.3}),
            "claude-sonnet-5 does not accept temperature",
            id="sonnet-with-temperature",
        ),
        pytest.param(
            agent(transfer={"targets": [{"label": "Desk", "e164": "+919000000001"}] * 2}),
            "duplicate transfer labels: Desk",
            id="duplicate-transfer-labels",
        ),
        pytest.param(
            agent(transfer={"targets": [{"label": "Desk", "e164": "9000000001"}]}),
            "String should match pattern",
            id="transfer-not-e164",
        ),
        pytest.param(agent(directions=[]), "at least 1 item", id="empty-directions"),
        pytest.param(
            agent(directions=["inbound", "inbound"]), "duplicate directions: inbound", id="duplicate-directions"
        ),
        pytest.param(agent(directions=["web"]), "Input should be 'inbound' or 'outbound'", id="web-direction"),
    ],
)
def test_agent_validators(payload, message):
    with pytest.raises(ValidationError, match=message):
        AgentConfig.model_validate(payload)


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param(
            intake(tools=["switch_language", "switch_language"]),
            "step intake lists tool switch_language twice",
            id="duplicate",
        ),
        pytest.param(
            full(tools={"builtins": {"switch_language": False}}),
            "step intake uses switch_language but tools.builtins.switch_language is off",
            id="toggle-off",
        ),
        pytest.param(intake(tools=["end_call"]), "Input should be 'transfer_to_human'", id="not-a-step-tool"),
    ],
)
def test_step_tools_are_unique_and_enabled(payload, message):
    with pytest.raises(ValidationError, match=message):
        AgentConfig.model_validate(payload)


def test_sonnet_effort_is_low_or_unset():
    assert AgentLlm(model=SONNET, effort="low").effort == "low"
    assert AgentLlm(model=SONNET).effort is None
    with pytest.raises(ValidationError, match="Input should be 'low'"):
        AgentLlm.model_validate({"model": SONNET, "effort": "medium"})


@pytest.mark.parametrize(
    "temperature, message",
    [(0, None), (1, None), (-0.1, "greater than or equal to 0"), (1.1, "less than or equal to 1")],
)
def test_haiku_temperature_is_between_0_and_1(temperature, message):
    if message is None:
        assert AgentLlm(temperature=temperature).temperature == temperature
        return
    with pytest.raises(ValidationError, match=message):
        AgentLlm(temperature=temperature)


@pytest.mark.parametrize(
    "type_, default, refused",
    [
        ("boolean", "yes", True),
        ("boolean", 1, True),
        ("number", True, True),
        ("number", 2.5, False),
        ("string", "a", False),
        ("string", None, False),
    ],
)
def test_variable_default_matches_its_type(type_, default, refused):
    payload = {"key": "x", "type": type_, "default": default}
    if not refused:
        assert VariableDef.model_validate(payload).default == default
        return
    with pytest.raises(ValidationError, match=f"variable x default does not match type {type_}"):
        VariableDef.model_validate(payload)


def test_json_schema_generates_for_agent_and_persona():
    agent_schema = AgentConfig.model_json_schema()
    persona_schema = PersonaConfig.model_json_schema()
    assert set(agent_schema["required"]) == {
        "purpose",
        "disclosure_purpose",
        "directions",
        "mode",
        "languages",
        "instructions",
        "default_persona_id",
    }
    assert set(persona_schema["required"]) == {
        "display_name",
        "tone",
        "languages",
        "address_style",
        "voice_by_language",
    }
    assert agent_schema["additionalProperties"] is False and persona_schema["additionalProperties"] is False
    assert PersonaConfig.model_validate(PERSONA_FULL).languages == ["hi-IN", "en-IN"]
