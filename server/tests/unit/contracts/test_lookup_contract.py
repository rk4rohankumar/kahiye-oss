import pytest
from fixtures import CALL_ID, CONTACT_ID, PHONE_NUMBER_ID
from pydantic import ValidationError

from kahiye.contracts.lookup import LOOKUP_VERSION, LookupContact, LookupRequest, LookupResponse

SPEC_MATCHED = {
    "found": True,
    "contact": {
        "external_id": "E123",
        "name": "Asha Verma",
        "first_name": "Asha",
        "language": "hi-IN",
        "timezone": "Asia/Kolkata",
        "attributes": {"segment": "premium", "plan": "care_plus"},
    },
    "candidates": None,
    "routing": {"agent": "checkin", "persona": "meera"},
    "variables": {"next_visit_date": "2026-10-02"},
}
REQUEST = {
    "version": "2026-10-01",
    "request_id": "req_0192f3a1c7b24e0f9a1d",
    "call": {
        "id": CALL_ID,
        "direction": "inbound",
        "from": "+919000000001",
        "to": "+919000000021",
        "number_id": PHONE_NUMBER_ID,
        "campaign": None,
        "is_test": False,
    },
    "contact": {"phone": "+919000000001", "external_id": None, "contact_id": CONTACT_ID},
}


def test_spec_matched_response_parses():
    parsed = LookupResponse.model_validate(SPEC_MATCHED)
    assert parsed.found is True
    assert parsed.contact is not None and parsed.contact.first_name == "Asha"
    assert parsed.routing is not None and parsed.routing.persona == "meera"
    assert LookupResponse.model_validate({}) == LookupResponse(found=False)


def test_first_name_defaults_to_first_token_of_name():
    assert LookupContact.model_validate({"name": "  Rakesh Kumar Verma"}).first_name == "Rakesh"
    assert LookupContact.model_validate({"name": "Asha", "first_name": "Ashu"}).first_name == "Ashu"
    assert LookupContact.model_validate({}).first_name is None
    assert LookupContact.model_validate({"name": "   "}).first_name is None


def test_response_ignores_unknown_keys():
    parsed = LookupResponse.model_validate({"found": True, "extra": 1, "contact": {"name": "A", "frist_name": "B"}})
    assert parsed.found is True
    assert parsed.contact is not None and parsed.contact.first_name == "A"
    with pytest.raises(ValidationError):
        LookupResponse.model_validate({"found": "maybe"})
    with pytest.raises(ValidationError):
        LookupContact.model_validate({"timezone": "IST"})


def test_four_candidates_are_refused():
    LookupResponse.model_validate({"found": True, "candidates": [{"name": "A"}] * 3})
    with pytest.raises(ValidationError, match="at most 3 items"):
        LookupResponse.model_validate({"found": True, "candidates": [{"name": "A"}] * 4})
    with pytest.raises(ValidationError, match="at most 50 items"):
        LookupResponse.model_validate({"variables": {f"k{i}": i for i in range(51)}})


def test_request_serialises_from_alias():
    parsed = LookupRequest.model_validate(REQUEST)
    dumped = parsed.model_dump(mode="json", by_alias=True)
    assert dumped["call"]["from"] == "+919000000001"
    assert dumped == REQUEST
    assert parsed.version == LOOKUP_VERSION == "2026-10-01"
    with pytest.raises(ValidationError):
        LookupRequest.model_validate(REQUEST | {"extra": 1})


def test_request_version_literal_is_lookup_version():
    from typing import get_args

    assert get_args(LookupRequest.model_fields["version"].annotation) == (LOOKUP_VERSION,)
    assert LookupRequest.model_json_schema()["properties"]["version"]["const"] == LOOKUP_VERSION
