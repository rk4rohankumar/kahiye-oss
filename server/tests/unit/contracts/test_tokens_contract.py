import pytest
from pydantic import ValidationError

from kahiye.contracts import PURPOSE_CODES, CallTokenClaims

CLAIMS = {
    "call_id": "00000000-0000-4000-8000-000000000001",
    "tenant_id": "0199a6f0-0000-7000-8000-000000000010",
    "exp": 1790500576,
    "kid": 1,
    "purpose": "media",
}


def test_purpose_codes_are_the_wire_contract():
    assert PURPOSE_CODES == {"media": 1, "callback": 2, "test": 3, "play": 4}


@pytest.mark.parametrize("field, value", [("exp", -1), ("exp", 2**32), ("kid", -1), ("kid", 256), ("purpose", "admin")])
def test_claims_refuse_values_outside_the_token_layout(field, value):
    assert CallTokenClaims.model_validate(CLAIMS).model_dump(mode="json") == CLAIMS
    with pytest.raises(ValidationError):
        CallTokenClaims.model_validate(CLAIMS | {field: value})
