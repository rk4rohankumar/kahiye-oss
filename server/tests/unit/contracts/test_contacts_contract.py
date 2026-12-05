import pytest
from pydantic import TypeAdapter, ValidationError

from kahiye.contracts.common import Timezone
from kahiye.contracts.configapi import PreviewRequest
from kahiye.contracts.contacts import BulkUpsert, ContactAttributeDef, ContactUpsert
from kahiye.contracts.integrationsapi import LookupAuthIn, LookupIntegrationPut

ATTR = {"key": "segment", "label": "Segment"}


def test_enum_attribute_needs_values_and_others_refuse_them():
    assert ContactAttributeDef.model_validate(ATTR | {"type": "enum", "enum_values": ["basic", "premium"]})
    assert ContactAttributeDef.model_validate(ATTR | {"type": "string"}).enum_values is None
    for bad, message in [
        ({"type": "enum"}, "enum attributes need 1-50 enum_values"),
        ({"type": "enum", "enum_values": []}, "enum attributes need 1-50 enum_values"),
        ({"type": "enum", "enum_values": [f"v{i}" for i in range(51)]}, "enum attributes need 1-50 enum_values"),
        ({"type": "enum", "enum_values": ["a", "a"]}, "duplicate enum_values: a"),
        ({"type": "string", "enum_values": ["a"]}, "only enum attributes take enum_values"),
        ({"type": "number", "enum_values": []}, "only enum attributes take enum_values"),
        ({"type": "string", "label": ""}, "at least 1 character"),
        ({"type": "string", "key": "Segment"}, "String should match pattern"),
    ]:
        with pytest.raises(ValidationError, match=message):
            ContactAttributeDef.model_validate(ATTR | bad)


def test_reserved_auth_header_names_are_refused():
    assert LookupAuthIn.model_validate({"type": "header", "header_name": "X-Api-Key", "token": "t"})
    for name in ("X-Kahiye-Signature", "x-kahiye-request-id", "Host", "content-type", "Content-Length"):
        with pytest.raises(ValidationError) as err:
            LookupAuthIn.model_validate({"type": "header", "header_name": name, "token": "t"})
        assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("reserved_header", ("header_name",))]
    for bad in ("X Api", "", "a" * 65, "X_Api"):
        with pytest.raises(ValidationError):
            LookupAuthIn.model_validate({"type": "header", "header_name": bad, "token": "t"})


def test_none_takes_no_token_and_header_needs_a_name():
    assert LookupIntegrationPut.model_validate({"url": "https://crm.example.test/lookup"}).auth.type == "none"
    # A missing token on bearer/header auth means "keep the stored one"; put_lookup refuses it when none is stored.
    assert LookupAuthIn.model_validate({"type": "bearer"}).token is None
    assert LookupAuthIn.model_validate({"type": "header", "header_name": "X-Api-Key"}).token is None
    for bad in (
        {"type": "header", "token": "t"},
        {"type": "none", "token": "t"},
        {"type": "bearer", "token": "t", "header_name": "X-Api-Key"},
    ):
        with pytest.raises(ValidationError):
            LookupAuthIn.model_validate(bad)


def test_auth_token_is_bounded_and_has_no_control_characters():
    assert LookupAuthIn.model_validate({"type": "bearer", "token": "t" * 4096}).token == "t" * 4096
    for bad in ("", "t" * 4097, "abc\ndef", "abc\x00", "tab\there", "del\x7f"):
        with pytest.raises(ValidationError):
            LookupAuthIn.model_validate({"type": "bearer", "token": bad})


def test_lookup_url_must_be_https():
    for bad in ("http://crm.example.test/lookup", "https://", "ftp://x.test", "crm.example.test", "https://a b.test"):
        with pytest.raises(ValidationError, match="https"):
            LookupIntegrationPut.model_validate({"url": bad})
    with pytest.raises(ValidationError):
        LookupIntegrationPut.model_validate({"url": "https://crm.example.test/lookup", "timeout_ms": 1500})


def test_timezone_must_be_a_known_zone():
    adapter = TypeAdapter(Timezone)
    assert adapter.validate_python("Asia/Kolkata") == "Asia/Kolkata"
    for bad in ("IST", "Asia/Nowhere", "", "../etc/passwd", "a" * 65, "asia/kolkata", "Factory", "posixrules"):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)
    with pytest.raises(ValidationError):
        ContactUpsert.model_validate({"phone": "9000000001", "timezone": "IST"})


def test_bulk_upsert_takes_one_to_five_hundred():
    BulkUpsert.model_validate({"contacts": [{"phone": "9000000001"}] * 500})
    for count in (0, 501):
        with pytest.raises(ValidationError):
            BulkUpsert.model_validate({"contacts": [{"phone": "9000000001"}] * count})
    with pytest.raises(ValidationError, match="at least 1 character"):
        ContactUpsert.model_validate({"phone": "9000000001", "external_id": ""})


def test_draft_preview_names_its_agent():
    assert PreviewRequest.model_validate({"direction": "inbound"}).agent is None
    assert PreviewRequest.model_validate({"direction": "inbound", "draft": True, "agent": "checkin"}).draft
    with pytest.raises(ValidationError) as err:
        PreviewRequest.model_validate({"direction": "inbound", "draft": True})
    assert [e["loc"] for e in err.value.errors()] == [("agent",)]


def test_attribute_values_keep_line_breaks_but_fields_refuse_them():
    notes = "first line\r\nsecond\tline\nthird"
    assert ContactUpsert(phone="+919000000001", attributes={"notes": notes}).attributes["notes"] == notes
    for bad in ({"name": "two\nlines"}, {"external_id": "a\rb"}, {"phone": "+91900\n0000001"}):
        with pytest.raises(ValidationError):
            ContactUpsert.model_validate({"phone": "+919000000001"} | bad)
    for attributes in ({"notes": "nul\x00here"}, {"notes": "bell\x07"}, {"no\ntes": "ok"}):
        with pytest.raises(ValidationError):
            ContactUpsert(phone="+919000000001", attributes=attributes)
