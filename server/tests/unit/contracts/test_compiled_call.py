import copy
from typing import Any

import pytest
from fixtures import AGENT_VERSION_ID, CALL_ID, DISCLOSURE_VERSION, PERSONA_VERSION_ID, TENANT_ID, TOOL_ID
from pydantic import ValidationError
from test_turn_profile import PSTN_C

from kahiye.contracts import CompiledCall, TurnProfile, config_hash
from kahiye.contracts.agent import AgentLlm
from kahiye.contracts.common import HAIKU, SONNET
from kahiye.contracts.compiled import LlmParams, PolicyEscalation, PolicyOpening

STAGED_1C = {
    "call": {"id": CALL_ID, "tenant_id": TENANT_ID, "direction": "inbound", "is_test": False, "contact_id": None},
    "versions": {"agent_version_id": AGENT_VERSION_ID, "persona_version_id": PERSONA_VERSION_ID},
    "language": {"pinned": "hi-IN", "allowed": ["hi-IN"], "code_switch": "hinglish"},
    "fixed_texts": {
        "hi-IN": {
            "disclosure": {"text": "Yeh ek automated call hai, aur ise record kiya ja raha hai."},
            "greeting": {"text": "Namaste! Main aapki kya madad kar sakta hoon?"},
            "farewell": {"text": "Dhanyavaad, namaste."},
        }
    },
    "flow": {
        "role_message": "You are Sahayak, the demo agent. Help the caller, then end the call politely.",
        "initial_node": "main",
        "nodes": {
            "main": {
                "task_messages": [
                    {"role": "user", "content": "<call connected>"},
                    {"role": "assistant", "content": "Namaste! Main aapki kya madad kar sakta hoon?"},
                ],
                "functions": [
                    {
                        "name": "end_call",
                        "description": "End the call",
                        "properties": {"reason": {"type": "string", "enum": ["goals_met", "callee_request", "other"]}},
                        "required": ["reason"],
                    }
                ],
                "pre_identity": True,
            }
        },
    },
    "tools": [{"name": "end_call", "kind": "builtin"}],
    "providers": {
        "stt": {"language_code": "hi-IN"},
        "tts": {"hi-IN": {"speaker": "shubh", "pace": 1.0}},
        "llm": {"primary": {"model": "claude-haiku-4-5", "max_tokens": 200}},
    },
    "turn_profile": {
        "name": "pstn_c",
        "version": 1,
        "config": PSTN_C,
        "hash": config_hash(TurnProfile.model_validate(PSTN_C)),
    },
    "policies": {"recording": True, "limits": {"max_duration_s": 600, "silence_probe_s": 8, "max_probes": 2}},
    "compliance": {"disclosure_template_version": DISCLOSURE_VERSION, "recording": True, "purpose": "service"},
}
EXECUTOR = {"url": "https://example.test/tools/order", "result_mapping": {"mode": "full"}, "side_effect": False}
GO_WRAP = {"name": "go_wrap", "description": "Move on", "transition_to": "wrap"}
END_CALL = STAGED_1C["flow"]["nodes"]["main"]["functions"][0]


def changed(path: str, value: object) -> dict:
    payload = copy.deepcopy(STAGED_1C)
    *parents, last = path.split(".")
    target: Any = payload
    for key in parents:
        target = target[int(key) if isinstance(target, list) else key]
    target[int(last) if isinstance(target, list) else last] = value
    return payload


def test_staged_1c_plan_validates_and_leaves_later_fields_at_defaults():
    plan = CompiledCall.model_validate(STAGED_1C)
    assert plan.plan_schema_version == 1
    assert plan.language.allowed == [plan.language.pinned]
    assert set(plan.fixed_texts["hi-IN"]) == {"disclosure", "greeting", "farewell"}
    assert list(plan.flow.nodes) == ["main"] and plan.flow.nodes["main"].pre_identity is True
    assert [message.role for message in plan.flow.nodes["main"].task_messages] == ["user", "assistant"]
    assert [(tool.name, tool.kind, tool.executor) for tool in plan.tools] == [("end_call", "builtin", None)]
    assert plan.call.candidates == []
    assert (plan.versions.ruleset_version, plan.versions.memory_digest_version) == (None, None)
    assert (plan.providers.stt.provider, plan.providers.stt.model, plan.providers.stt.mode) == (
        "sarvam",
        "saaras:v4",
        "codemix",
    )
    assert plan.providers.llm.fallbacks == []
    assert plan.providers.llm.ttft_watchdog_s == 3.5
    assert plan.providers.tts_fallback is None
    assert plan.policies.faults is None
    assert plan.policies.transfer.targets == []
    assert plan.policies.model_dump(include={"memory", "identity", "voicemail", "escalation", "opt_out"}) == {
        "memory": {"read": False, "write": False},
        "identity": {"check": "none", "on_denied": "end_call"},
        "voicemail": {"action": "hangup"},
        "escalation": {"phrases": {}},
        "opt_out": {"phrases": {}},
    }
    assert (plan.extraction.fields, plan.extraction.outcomes) == ([], [])


def test_plan_schema_version_2_is_refused():
    with pytest.raises(ValidationError, match="Input should be 1"):
        CompiledCall.model_validate(STAGED_1C | {"plan_schema_version": 2})


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param(
            changed("versions.agent_draft_revision", 3),
            "exactly one of agent_version_id and agent_draft_revision",
            id="both-agent-refs",
        ),
        pytest.param(
            changed("versions.agent_version_id", None),
            "exactly one of agent_version_id and agent_draft_revision",
            id="neither-agent-ref",
        ),
        pytest.param(
            changed("language.allowed", ["en-IN"]), "pinned locale hi-IN is not allowed", id="pinned-not-allowed"
        ),
        pytest.param(
            changed("flow.initial_node", "start"), "initial_node start is not a node", id="unknown-initial-node"
        ),
        pytest.param(
            changed("flow.nodes.main.functions", [GO_WRAP]),
            "function go_wrap of node main transitions to unknown node wrap",
            id="unknown-transition",
        ),
        pytest.param(
            changed("flow.nodes.main.functions", [GO_WRAP | {"name": "go wrap"}]),
            "String should match pattern",
            id="bad-function-name",
        ),
        pytest.param(
            changed("tools.0.executor", EXECUTOR),
            "executor must be set exactly when kind is tenant",
            id="executor-on-builtin",
        ),
        pytest.param(
            changed("tools", [{"name": "check_order", "kind": "tenant"}]),
            "executor must be set exactly when kind is tenant",
            id="tenant-tool-without-executor",
        ),
        pytest.param(
            changed("tools", [{"name": TOOL_ID, "kind": "tenant", "executor": EXECUTOR | {"timeout_ms": 9000}}]),
            "less than or equal to 8000",
            id="tool-timeout-over-8s",
        ),
        pytest.param(
            changed("providers.llm.primary.effort", "low"),
            "claude-haiku-4-5 does not accept effort or thinking",
            id="haiku-with-effort",
        ),
        pytest.param(
            changed("providers.llm.primary.thinking", "disabled"),
            "claude-haiku-4-5 does not accept effort or thinking",
            id="haiku-with-thinking",
        ),
        pytest.param(
            changed("providers.llm.primary", {"model": "claude-sonnet-5", "effort": "low"}),
            "claude-sonnet-5 needs thinking",
            id="sonnet-without-thinking",
        ),
        pytest.param(
            changed(
                "providers.llm.primary",
                {"model": "claude-sonnet-5", "effort": "low", "thinking": "disabled", "temperature": 0.3},
            ),
            "claude-sonnet-5 does not accept temperature",
            id="sonnet-with-temperature",
        ),
        pytest.param(changed("providers.tts", {}), "at least 1 item", id="no-tts-voice"),
        pytest.param(
            changed("flow.nodes.main.task_messages", [{"role": "system", "content": "Help the caller."}]),
            "Input should be 'user' or 'assistant'",
            id="system-task-message",
        ),
        pytest.param(changed("turn_profile.hash", "abc"), "String should match pattern", id="bad-profile-hash"),
        pytest.param(
            changed("turn_profile.hash", "sha256:" + "0" * 64), "hash does not match config", id="stale-profile-hash"
        ),
        pytest.param(changed("turn_profile.name", "pstn_b"), "name and version must match config", id="profile-name"),
        pytest.param(changed("turn_profile.version", 2), "name and version must match config", id="profile-version"),
        pytest.param(
            changed("fixed_texts.hi-IN.hello", {"text": "Hi"}),
            "Input should be 'disclosure'",
            id="unknown-fixed-text-key",
        ),
        pytest.param(changed("policies.limits", None), "Input should be a valid dictionary", id="limits-required"),
    ],
)
def test_compiled_validators(payload, message):
    with pytest.raises(ValidationError, match=message):
        CompiledCall.model_validate(payload)


def test_sonnet_needs_low_effort_and_explicit_thinking_and_no_temperature():
    assert (SONNET, HAIKU) == ("claude-sonnet-5", "claude-haiku-4-5")
    for thinking in ("disabled", "adaptive_low"):
        params = LlmParams(model=SONNET, effort="low", thinking=thinking)
        assert (params.model, params.effort, params.thinking, params.temperature) == (SONNET, "low", thinking, None)
    for payload, message in [
        ({"thinking": "disabled"}, "claude-sonnet-5 needs effort low"),
        ({"effort": "medium", "thinking": "disabled"}, "claude-sonnet-5 needs effort low"),
        ({"effort": "low"}, "claude-sonnet-5 needs thinking"),
        (
            {"effort": "low", "thinking": "disabled", "temperature": 0.3},
            "claude-sonnet-5 does not accept temperature",
        ),
    ]:
        with pytest.raises(ValidationError, match=message):
            LlmParams.model_validate({"model": SONNET} | payload)


def test_sonnet_5_5_is_refused_until_its_thinking_modes_are_evaluated():
    for model, payload in [
        (LlmParams, {"model": "claude-sonnet-5-5", "effort": "low", "thinking": "disabled"}),
        (AgentLlm, {"model": "claude-sonnet-5-5"}),
    ]:
        with pytest.raises(ValidationError) as err:
            model.model_validate(payload)
        assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("literal_error", ("model",))]


def test_haiku_refuses_effort_and_thinking():
    assert LlmParams(model=HAIKU, temperature=0.3).temperature == 0.3
    for payload in ({"effort": "low"}, {"thinking": "disabled"}, {"effort": "low", "thinking": "adaptive_low"}):
        with pytest.raises(ValidationError, match="claude-haiku-4-5 does not accept effort or thinking"):
            LlmParams.model_validate({"model": HAIKU} | payload)


def test_policy_flags_at_their_defaults_leave_the_dump_unchanged():
    policies = CompiledCall.model_validate(STAGED_1C).policies
    assert (policies.opening, policies.escalation) == (None, PolicyEscalation())
    dumped = policies.model_dump(mode="json")
    assert "opening" not in dumped and dumped["escalation"] == {"phrases": {}}
    flagged = policies.model_copy(
        update={
            "opening": PolicyOpening(mode="wait_for_user", wait_s=1.5),
            "escalation": PolicyEscalation(enabled=True, warm_transfer=False),
        }
    ).model_dump(mode="json")
    assert flagged["opening"] == {"mode": "wait_for_user", "wait_s": 1.5}
    assert flagged["escalation"] == {"phrases": {}, "enabled": True, "warm_transfer": False}


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param(changed("tools", [{"name": "end_call", "kind": "builtin"}] * 2), "tool end_call is listed twice"),
        pytest.param(
            changed("flow.nodes.main.functions", [END_CALL, END_CALL]), "node main lists function end_call twice"
        ),
        pytest.param(changed("tools", []), "node main offers end_call, which is not in tools"),
        pytest.param(
            changed("providers.tts.en-IN", {"speaker": "shubh"}), "providers.tts must voice exactly language.allowed"
        ),
        pytest.param(
            changed("fixed_texts.en-IN", {"farewell": {"text": "Bye."}}), "fixed_texts locale en-IN is not allowed"
        ),
        pytest.param(changed("flow.nodes.main.pre_identity", False), "the initial node must be pre-identity"),
        pytest.param(changed("compliance.recording", False), "policies.recording and compliance.recording disagree"),
    ],
)
def test_cross_block_checks(payload, message):
    with pytest.raises(ValidationError, match=message):
        CompiledCall.model_validate(payload)


def test_flow_internal_functions_need_no_tool_spec():
    internal = [
        {"name": name, "description": name}
        for name in ("identity_confirmed", "identity_denied", "wrong_number", "go_on")
    ]
    plan = CompiledCall.model_validate(changed("flow.nodes.main.functions", [END_CALL, *internal]))
    assert [tool.name for tool in plan.tools] == ["end_call"]


@pytest.mark.parametrize(
    "payload, message",
    [
        pytest.param(
            changed("policies.transfer", {"targets": [{"label": "", "e164": "+919000000005"}]}),
            "at least 1 character",
            id="empty-transfer-label",
        ),
        pytest.param(
            changed("call.candidates", [CALL_ID, TENANT_ID, AGENT_VERSION_ID, PERSONA_VERSION_ID]),
            "at most 3 items",
            id="four-candidates",
        ),
        pytest.param(changed("providers.llm.primary.max_tokens", 0), "greater than 0", id="zero-max-tokens"),
    ],
)
def test_compiled_bounds_are_tight(payload, message):
    with pytest.raises(ValidationError, match=message):
        CompiledCall.model_validate(payload)
