import pytest

from kahiye.compiler import (
    DECLINE_RECORDING,
    END_CALL,
    MESSAGE_FIELDS,
    OPT_OUT,
    Builtins,
    builtins_for,
    escalate_spec,
    go_spec,
    platform_note_text,
    save_answers_spec,
    switch_language_spec,
    transfer_spec,
)
from kahiye.contracts.agent import Exit, FieldDef

E164 = r"^\+[1-9]\d{7,14}$"


def test_platform_note_text_wraps_the_text_in_one_block():
    assert (
        platform_note_text("node", "Ask for the day.") == '<platform_note kind="node">Ask for the day.</platform_note>'
    )


def test_built_in_specs_have_their_schemas():
    assert (OPT_OUT.name, OPT_OUT.properties, OPT_OUT.required) == ("opt_out", {}, [])
    assert (DECLINE_RECORDING.name, DECLINE_RECORDING.properties) == ("decline_recording", {})
    assert OPT_OUT.description and DECLINE_RECORDING.description and END_CALL.name == "end_call"
    escalate = escalate_spec()
    assert (escalate.name, escalate.properties, escalate.required) == (
        "escalate",
        {"reason": {"type": "string", "maxLength": 200}},
        ["reason"],
    )
    transfer = transfer_spec(["Front desk", "Billing"])
    assert (transfer.name, transfer.properties, transfer.required) == (
        "transfer_to_human",
        {"target": {"type": "string", "enum": ["Front desk", "Billing"]}},
        ["target"],
    )
    assert transfer.description == (
        "Connect the caller to a person. Use only when the caller asks for a person or the instructions say so."
    )
    switch = switch_language_spec(["hi-IN", "en-IN"])
    assert (switch.name, switch.properties, switch.required) == (
        "switch_language",
        {"locale": {"type": "string", "enum": ["hi-IN", "en-IN"]}},
        ["locale"],
    )
    assert "Call it first" in switch.description and "Never reply in another language" in switch.description


def test_go_spec_is_a_guarded_transition():
    exit = Exit(name="done", description="The day is known", to="wrap", requires_fields=["callback_day"])
    go = go_spec(exit, "wrap__c2")
    assert (go.name, go.description, go.transition_to, go.requires_fields) == (
        "go_done",
        "Call as soon as this is true: The day is known. The platform then starts the next step."
        " Do not ask the next step's questions yourself.",
        "wrap__c2",
        ["callback_day"],
    )
    assert (go.properties, go.required) == ({}, [])


def test_save_answers_schema_from_collect_in_call_fields():
    fields = [
        FieldDef(key="name", type="string", description="Full name"),
        FieldDef(key="age", type="number"),
        FieldDef(key="consent", type="boolean"),
        FieldDef(key="plan", type="enum", enum_values=["basic", "plus"]),
        FieldDef(key="visit_on", type="date"),
        FieldDef(key="callback", type="phone"),
    ]
    spec = save_answers_spec(fields)
    assert (spec.name, spec.required, spec.transition_to) == ("save_answers", [], None)
    assert spec.properties == {
        "name": {"type": "string", "description": "Full name"},
        "age": {"type": "number"},
        "consent": {"type": "boolean"},
        "plan": {"type": "string", "enum": ["basic", "plus"]},
        "visit_on": {"type": "string", "format": "date"},
        "callback": {"type": "string", "pattern": E164},
    }


def test_message_fields_are_the_reserved_message_schema():
    assert [(f.key, f.type) for f in MESSAGE_FIELDS] == [
        ("caller_name", "string"),
        ("callback_e164", "phone"),
        ("text", "string"),
        ("urgent_hint", "boolean"),
    ]
    assert list(save_answers_spec(MESSAGE_FIELDS).properties) == ["caller_name", "callback_e164", "text", "urgent_hint"]


NONE = Builtins(escalate=False, decline_recording=False, transfer_labels=(), switch_locales=())
POLICIES = Builtins(escalate=True, decline_recording=True, transfer_labels=(), switch_locales=())
OPTIONAL = Builtins(
    escalate=False, decline_recording=False, transfer_labels=("Desk",), switch_locales=("hi-IN", "en-IN")
)
BOTH = ("transfer_to_human", "switch_language")


@pytest.mark.parametrize(
    "builtins, tools, expected",
    [
        pytest.param(NONE, (), ["end_call", "opt_out"], id="always"),
        pytest.param(POLICIES, (), ["end_call", "opt_out", "escalate", "decline_recording"], id="policies"),
        pytest.param(OPTIONAL, BOTH, ["end_call", "opt_out", "transfer_to_human", "switch_language"], id="optional"),
        pytest.param(OPTIONAL, ("switch_language",), ["end_call", "opt_out", "switch_language"], id="step-tools"),
        pytest.param(NONE, BOTH, ["end_call", "opt_out"], id="unavailable"),
    ],
)
def test_builtins_for_follows_policies_and_step_tools(builtins, tools, expected):
    assert [spec.name for spec in builtins_for(builtins, tools)] == expected
