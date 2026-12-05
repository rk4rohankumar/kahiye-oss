from uuid import UUID

import pytest
from pydantic import ValidationError

from kahiye.contracts import CallRequest, TestCallCreate
from kahiye.contracts.webrtc import IceCandidateIn, IcePatch, WebRTCOffer

AGENT_ID = UUID("0199a6f0-0000-7000-8000-000000000001")


def test_test_call_defaults_to_draft_and_narrowband():
    body = TestCallCreate(agent_id=AGENT_ID)
    assert (body.draft, body.narrowband, body.persona_id, body.faults, body.variables) == (True, True, None, None, {})


def test_test_call_refuses_reserved_variable_names():
    with pytest.raises(ValidationError) as err:
        TestCallCreate(agent_id=AGENT_ID, variables={"_faults": 1})
    assert err.value.errors()[0]["type"] == "reserved_variable"
    assert TestCallCreate(agent_id=AGENT_ID, variables={"name": "Asha", "n": 1}).variables == {"name": "Asha", "n": 1}


def test_test_call_request_round_trips_narrowband():
    assert CallRequest(source="test_call", narrowband=False).model_dump()["narrowband"] is False
    assert "narrowband" not in CallRequest(source="test_call").model_dump()


def test_webrtc_offer_ignores_unknown_keys_and_caps_sdp():
    offer = WebRTCOffer.model_validate({"sdp": "v=0", "type": "offer", "extra": 1})
    assert (offer.sdp, offer.pc_id, offer.restart_pc) == ("v=0", None, None)
    with pytest.raises(ValidationError):
        WebRTCOffer(sdp="x" * 20_001, type="offer")
    with pytest.raises(ValidationError):
        WebRTCOffer.model_validate({"sdp": "v=0", "type": "answer"})


def test_ice_patch_caps_candidates():
    candidate = IceCandidateIn(candidate="c", sdp_mid=None, sdp_mline_index=None)
    assert IcePatch(pc_id="p", candidates=[candidate] * 50)
    with pytest.raises(ValidationError):
        IcePatch(pc_id="p", candidates=[candidate] * 51)
    with pytest.raises(ValidationError):
        IceCandidateIn(candidate="x" * 1_001, sdp_mid=None, sdp_mline_index=None)


def test_ice_patch_bounds_ids_and_defaults_the_mid():
    candidate = IceCandidateIn(candidate="c")
    assert (candidate.sdp_mid, candidate.sdp_mline_index) == (None, None)
    assert IcePatch(pc_id="p" * 128, candidates=[IceCandidateIn(candidate="c", sdp_mid="m" * 128)])
    with pytest.raises(ValidationError):
        IcePatch(pc_id="p" * 129, candidates=[])
    with pytest.raises(ValidationError):
        IceCandidateIn(candidate="c", sdp_mid="m" * 129)
    with pytest.raises(ValidationError):
        WebRTCOffer(sdp="v=0", type="offer", pc_id="p" * 129)


def test_test_call_bounds_variable_keys_and_values():
    assert TestCallCreate(agent_id=AGENT_ID, variables={"k" * 64: "v" * 1000})
    with pytest.raises(ValidationError):
        TestCallCreate(agent_id=AGENT_ID, variables={"k" * 65: 1})
    with pytest.raises(ValidationError):
        TestCallCreate(agent_id=AGENT_ID, variables={"name": "v" * 1001})
