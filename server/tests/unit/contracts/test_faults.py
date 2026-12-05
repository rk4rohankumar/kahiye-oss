import pytest
from pydantic import ValidationError

from kahiye.contracts import Faults

FAULTS = {
    "drop_tool_calls": ["end_call", "opt_out"],
    "stt_fail_after_s": 5.0,
    "llm_ttft_delay_s": 4.0,
    "lookup_hang": True,
    "engine_exit_after_s": 20.0,
    "engine_exit_before_media": True,
}


@pytest.mark.parametrize("field", list(Faults.model_fields))
def test_faults_accept_each_field_alone(field):
    faults = Faults.model_validate({field: FAULTS[field]})
    assert faults.model_dump(exclude_none=True) == {field: FAULTS[field]}


def test_empty_faults_are_refused():
    for payload in ({}, {"lookup_hang": None, "stt_fail_after_s": None}):
        with pytest.raises(ValidationError, match="faults must inject at least one fault"):
            Faults.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"drop_tool_calls": []},
        {"lookup_hang": False},
        {"engine_exit_before_media": False},
        {"lookup_hang": False, "drop_tool_calls": []},
    ],
)
def test_faults_that_inject_nothing_are_refused(payload):
    with pytest.raises(ValidationError, match="faults must inject at least one fault"):
        Faults.model_validate(payload)


def test_one_real_fault_with_a_false_flag_validates():
    faults = Faults.model_validate({"stt_fail_after_s": 20, "lookup_hang": False})
    assert faults.model_dump(exclude_none=True) == {"stt_fail_after_s": 20.0, "lookup_hang": False}


def test_drop_tool_calls_only_builtins():
    with pytest.raises(ValidationError) as err:
        Faults.model_validate({"drop_tool_calls": ["end_call", "go_done"]})
    assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("literal_error", ("drop_tool_calls", 1))]


def test_fault_delays_must_be_positive():
    for field in ("stt_fail_after_s", "llm_ttft_delay_s", "engine_exit_after_s"):
        with pytest.raises(ValidationError, match="greater than 0"):
            Faults.model_validate({field: 0})
