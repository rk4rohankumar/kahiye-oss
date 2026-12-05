from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.routing.catalogue import BASE_FIELDS, OPS_BY_TYPE, field_catalogue


def test_catalogue_adds_one_field_per_attribute() -> None:
    attrs = [
        ContactAttributeDef(key="segment", type="string", label="Segment"),
        ContactAttributeDef(key="tier", type="enum", enum_values=["gold", "silver"], label="Tier"),
    ]
    fields = field_catalogue(attrs)
    assert len(fields) == len(BASE_FIELDS) + 2
    by_name = {f.field: f for f in fields}
    seg = by_name["callee.attributes.segment"]
    assert (seg.type, seg.label, seg.ops) == ("string", "Segment", list(OPS_BY_TYPE["string"]))
    tier = by_name["callee.attributes.tier"]
    assert (tier.type, tier.enum_values, tier.label) == ("enum", ["gold", "silver"], "Tier")


def test_base_fields_match_the_spec() -> None:
    types = {f.field: f.type for f in BASE_FIELDS}
    assert types == {
        "callee.found": "boolean",
        "callee.source": "enum",
        "callee.language": "string",
        "lookup.outcome": "enum",
        "lookup.ambiguous": "boolean",
        "call.direction": "enum",
        "call.number": "string",
        "call.campaign": "string",
        "call.local_hour": "number",
        "call.local_time": "time",
        "call.weekday": "weekday",
        "contact.calls_count": "number",
        "contact.days_since_last_call": "number",
        "contact.last_outcome": "string",
    }
    enums = {f.field: f.enum_values for f in BASE_FIELDS if f.type == "enum"}
    assert enums["callee.source"] == ["upload", "lookup", "both", "none"]
    assert enums["call.direction"] == ["inbound", "outbound"]
    assert enums["lookup.outcome"] == [
        "matched",
        "ambiguous",
        "unmatched",
        "timeout",
        "error",
        "circuit_open",
        "not_configured",
    ]
    for f in BASE_FIELDS:
        assert f.ops == list(OPS_BY_TYPE[f.type])


def test_ops_by_type() -> None:
    assert OPS_BY_TYPE["time"] == ("time_between", "exists", "missing")
    assert OPS_BY_TYPE["weekday"] == ("weekday_in",)
    assert "gt" not in OPS_BY_TYPE["string"]
    assert "contains" in OPS_BY_TYPE["string"]
