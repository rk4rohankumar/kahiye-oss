import importlib
import pkgutil
from collections.abc import Iterator
from datetime import time
from typing import get_args, get_origin

import pytest
from pydantic import AnyUrl, BaseModel, TypeAdapter, ValidationError

import kahiye.contracts
from kahiye.contracts import E164, HHMM, Contract, Faults, HoursWindow, Identifier, Locale, TurnProfileRef
from kahiye.contracts.compiled import LlmParams
from kahiye.contracts.turn_profile import OutboundOpener, Vad

WEBRTC = "kahiye.contracts.webrtc"
LOOKUP = "kahiye.contracts.lookup"
LOOKUP_RESPONSES = {"LookupContact", "LookupRouting", "LookupResponse"}
VAD = {"analyzer": "silero", "confidence": 0.7, "start_secs": 0.4, "stop_secs": 0.2, "min_volume": 0.0}


def contract_models() -> set[type[BaseModel]]:
    found: set[type[BaseModel]] = set()
    for info in pkgutil.iter_modules(kahiye.contracts.__path__, "kahiye.contracts."):
        module = importlib.import_module(info.name)
        found |= {
            obj
            for obj in vars(module).values()
            if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == module.__name__
        }
    return found - {Contract}


def leaf_types(annotation: object) -> Iterator[object]:
    yield get_origin(annotation) or annotation
    for arg in get_args(annotation):
        yield from leaf_types(arg)


def test_every_contract_model_forbids_extra():
    models = contract_models()
    assert {"TurnProfileRef", "HoursWindow", "TurnProfile", "Vad", "Faults"} <= {m.__name__ for m in models}
    assert [m.__name__ for m in models if not issubclass(m, Contract)] == []
    lookup_responses = {m for m in models if m.__module__ == LOOKUP and m.__name__ in LOOKUP_RESPONSES}
    ignoring = {m for m in models if m.__module__ == WEBRTC} | lookup_responses
    assert {m.__name__ for m in lookup_responses} == LOOKUP_RESPONSES
    assert [m.__name__ for m in models - ignoring if m.model_config.get("extra") != "forbid"] == []
    assert {m.model_config.get("extra") for m in ignoring} == {"ignore"}


def test_contract_models_use_round_trip_safe_types():
    lossy = (set, frozenset, AnyUrl, time)
    assert [
        f"{model.__name__}.{name}"
        for model in contract_models()
        for name, field in model.model_fields.items()
        if any(isinstance(t, type) and issubclass(t, lossy) for t in leaf_types(field.annotation))
    ] == []
    assert [m.__name__ for m in contract_models() if m.model_computed_fields] == []


@pytest.mark.parametrize(
    "annotation, good, bad",
    [
        (Locale, ["hi-IN", "en-IN", "kok-IN"], ["hi", "hi_IN", "HI-in"]),
        (E164, ["+919000000001", "+15550000001"], ["919000000001", "+0919000000001", "+91 9000000001"]),
        (Identifier, ["goal", "field_2", "a" * 48], ["_x", "2x", "Goal", "a-b", "a" * 49]),
        (HHMM, ["00:00", "09:30", "23:59"], ["24:00", "9:30", "09:60"]),
    ],
    ids=["Locale", "E164", "Identifier", "HHMM"],
)
def test_shared_type_patterns(annotation, good, bad):
    adapter = TypeAdapter(annotation)
    assert [adapter.validate_python(v) for v in good] == good
    for value in bad:
        with pytest.raises(ValidationError):
            adapter.validate_python(value)


def test_turn_profile_ref_and_hours_window_rules():
    assert TurnProfileRef(name="pstn_c", version=1).model_dump() == {"name": "pstn_c", "version": 1}
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        TurnProfileRef(name="pstn_c", version=0)
    window = {"days": ["mon", "tue"], "start": "09:00", "end": "21:00"}
    assert HoursWindow.model_validate(window).model_dump() == window
    for bad, message in [
        ({"start": "21:00", "end": "09:00"}, "start must be before end"),
        ({"start": "09:00", "end": "09:00"}, "start must be before end"),
        ({"days": ["mon", "mon"]}, "duplicate days: mon"),
        ({"days": []}, "at least 1 item"),
        ({"days": ["monday"]}, "Input should be 'mon'"),
    ]:
        with pytest.raises(ValidationError, match=message):
            HoursWindow.model_validate(window | bad)


@pytest.mark.parametrize(
    "model, payload",
    [
        (Vad, VAD | {"start_secs": float("inf")}),
        (OutboundOpener, {"mode": "wait_for_user", "wait_s": float("nan")}),
        (Faults, {"stt_fail_after_s": 1e999}),
        (LlmParams, {"model": "claude-haiku-4-5", "temperature": float("inf")}),
    ],
    ids=["vad-inf", "opener-nan", "faults-overflow", "llm-inf"],
)
def test_contracts_refuse_non_finite_numbers(model, payload):
    with pytest.raises(ValidationError) as err:
        model.model_validate(payload)
    assert [e["type"] for e in err.value.errors()] == ["finite_number"]
