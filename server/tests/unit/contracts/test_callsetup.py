import re

import pytest
from fixtures import CALL_SETUP_FULL, CALL_SETUP_MINIMAL, CALLEE_FULL, DECISION_FULL, FULL
from pydantic import ValidationError

from kahiye.contracts import CalleeContext, CallSetupInputs, PreparedCall, RoutingDecision

REQUIRED = "phone_number_id and to_e164 are required unless direction is web; from_e164 is required for outbound"


@pytest.mark.parametrize("direction", ["inbound", "outbound"])
def test_call_setup_inputs_need_the_number_and_to_unless_web(direction):
    assert CallSetupInputs.model_validate(CALL_SETUP_MINIMAL).direction == "web"
    CallSetupInputs.model_validate(CALL_SETUP_FULL | {"direction": direction})
    for field in ("phone_number_id", "to_e164"):
        with pytest.raises(ValidationError, match=re.escape(REQUIRED)):
            CallSetupInputs.model_validate(CALL_SETUP_FULL | {"direction": direction, field: None})


def test_call_setup_inputs_require_from_only_for_outbound():
    inbound = CallSetupInputs.model_validate(CALL_SETUP_FULL | {"direction": "inbound", "from_e164": None})
    assert inbound.from_e164 is None
    with pytest.raises(ValidationError, match=re.escape(REQUIRED)):
        CallSetupInputs.model_validate(CALL_SETUP_FULL | {"direction": "outbound", "from_e164": None})


def test_call_setup_inputs_need_an_aware_now():
    with pytest.raises(ValidationError, match="Input should have timezone info"):
        CallSetupInputs.model_validate(CALL_SETUP_MINIMAL | {"now": "2026-09-27T10:30:00"})
    with pytest.raises(ValidationError, match="greater than 0"):
        CallSetupInputs.model_validate(CALL_SETUP_MINIMAL | {"lookup_budget_ms": 0})
    with pytest.raises(ValidationError, match="greater than or equal to 0"):
        CallSetupInputs.model_validate(CALL_SETUP_MINIMAL | {"retries": -1})


def test_prepared_call_hash_must_equal_the_compiled_hash():
    payload = FULL[PreparedCall]
    assert PreparedCall.model_validate(payload).config_hash == payload["config_hash"]
    with pytest.raises(ValidationError, match="config_hash does not match compiled"):
        PreparedCall.model_validate(payload | {"config_hash": "sha256:" + "0" * 64})


def test_callee_and_decision_bounds():
    candidate = CALLEE_FULL["candidates"][0]
    with pytest.raises(ValidationError, match="at most 3 items"):
        CalleeContext.model_validate(CALLEE_FULL | {"candidates": [candidate] * 4})
    with pytest.raises(ValidationError, match="Input should be 'matched'"):
        CalleeContext.model_validate({"lookup_outcome": "slow"})
    with pytest.raises(ValidationError, match="less than or equal to 5"):
        RoutingDecision.model_validate(DECISION_FULL | {"chosen": DECISION_FULL["chosen"] | {"rank": 6}})
