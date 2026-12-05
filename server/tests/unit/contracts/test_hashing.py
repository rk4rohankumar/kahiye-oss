import hashlib
import re

import pytest
from pydantic import BaseModel

from kahiye.contracts import Contract, Faults, canonical_json, config_hash


class Note(Contract):
    text: str
    counts: dict[str, int]


FAULTS = Faults(
    drop_tool_calls=["end_call"],
    stt_fail_after_s=5.0,
    llm_ttft_delay_s=4.0,
    lookup_hang=True,
    engine_exit_after_s=20.0,
    engine_exit_before_media=False,
)
CHANGED = {
    "drop_tool_calls": ["opt_out"],
    "stt_fail_after_s": 6.0,
    "llm_ttft_delay_s": 4.5,
    "lookup_hang": False,
    "engine_exit_after_s": 21.0,
    "engine_exit_before_media": True,
}


def test_config_hash_format_and_stability():
    note = Note(text="Café ₹", counts={"b": 2, "a": 1})
    digest = config_hash(note)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    assert config_hash(Note.model_validate_json(note.model_dump_json())) == digest
    assert config_hash(Note(text="Café ₹", counts={"a": 1, "b": 2})) == digest

    canonical = '{"counts":{"a":1,"b":2},"text":"Café ₹"}'.encode()
    assert canonical_json(note) == canonical
    assert digest == "sha256:" + hashlib.sha256(canonical).hexdigest()

    base = config_hash(FAULTS)
    assert config_hash(Faults.model_validate(FAULTS.model_dump(mode="json"))) == base
    assert set(CHANGED) == set(Faults.model_fields)
    for field, value in CHANGED.items():
        assert config_hash(FAULTS.model_copy(update={field: value})) != base, field


def test_canonical_json_refuses_nan():
    class Loose(BaseModel):
        value: float

    with pytest.raises(ValueError, match="Out of range float values are not JSON compliant"):
        canonical_json(Loose(value=float("nan")))
