import pytest
from pydantic import ValidationError
from test_turn_profile import PSTN_C

from kahiye.contracts import FAULTS_KEY, OVERRIDE_KEY, RESERVED_KEYS, CallCreate
from kahiye.outbound.intents import request_hash


@pytest.mark.parametrize(
    "variables",
    [{"_x": 1}, {"items": ["a", "b"]}, {"nested": {"a": 1}}, {f"k{i}": i for i in range(51)}],
    ids=["reserved", "list", "nested", "51-keys"],
)
def test_call_create_refuses_reserved_and_nested_variables(variables):
    with pytest.raises(ValidationError):
        CallCreate.model_validate({"to": "+919000000002", "variables": variables})


def test_call_create_keeps_flat_variables_and_lets_faults_through_to_the_service():
    variables = {"name": "Asha", "age": 71, "score": 0.5, "vip": True, "_faults": {"lookup_hang": True}}
    assert CallCreate.model_validate({"to": "+919000000002", "variables": variables}).variables == variables


def test_call_create_needs_an_offset_on_not_before():
    with pytest.raises(ValidationError, match="timezone"):
        CallCreate.model_validate({"to": "+919000000002", "not_before": "2026-10-05T10:00:00"})
    assert CallCreate.model_validate({"to": "+919000000002", "not_before": "2026-10-05T10:00:00+05:30"}).not_before


def test_call_create_refuses_unknown_fields_and_bad_numbers():
    for payload in ({"to": "+919000000002", "callback_url": "x"}, {"to": "9000000002"}):
        with pytest.raises(ValidationError):
            CallCreate.model_validate(payload)


def test_request_hash_ignores_default_spelling():
    bare = CallCreate.model_validate({"to": "+919000000002"})
    spelled = CallCreate.model_validate({"to": "+919000000002", "variables": {}, "contact": {}})
    other = CallCreate.model_validate({"to": "+919000000003"})
    assert request_hash(bare) == request_hash(spelled) != request_hash(other)
    assert len(request_hash(bare)) == 32


def test_reserved_keys_validate_as_faults_and_turn_profile():
    assert (FAULTS_KEY, OVERRIDE_KEY, RESERVED_KEYS) == (
        "_faults",
        "_turn_profile_override",
        ("_faults", "_turn_profile_override"),
    )
    variables = {"name": "Asha", "_faults": {"stt_fail_after_s": 20}, "_turn_profile_override": PSTN_C}
    assert CallCreate.model_validate({"to": "+919000000002", "variables": variables}).variables == variables


@pytest.mark.parametrize(
    "variables, loc, kind",
    [
        ({"_faults": {"stt_fail_after_s": -1}}, ("variables", "_faults", "stt_fail_after_s"), "greater_than"),
        ({"_faults": {"lookup_hang": False}}, ("variables", "_faults"), "value_error"),
        ({"_faults": {"lookup_hang": True, "x": 1}}, ("variables", "_faults", "x"), "extra_forbidden"),
        ({"_faults": "slow"}, ("variables", "_faults"), "model_type"),
        ({"_turn_profile_override": PSTN_C | {"vad": {}}}, ("variables", "_turn_profile_override", "vad"), "missing"),
    ],
    ids=["negative-delay", "no-op", "unknown-field", "not-an-object", "bad-profile"],
)
def test_malformed_faults_names_its_loc(variables, loc, kind):
    with pytest.raises(ValidationError) as err:
        CallCreate.model_validate({"to": "+919000000002", "variables": variables})
    errors = err.value.errors()
    assert all(e["loc"][: len(loc)] == loc for e in errors)
    assert kind in {e["type"] for e in errors}


@pytest.mark.parametrize("key", ["_x", "_turn_profile", "_faults_extra"])
def test_other_underscore_keys_stay_reserved(key):
    with pytest.raises(ValidationError, match=f"variable {key} is reserved"):
        CallCreate.model_validate({"to": "+919000000002", "variables": {key: {"lookup_hang": True}}})
