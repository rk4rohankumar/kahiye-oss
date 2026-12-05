import itertools
import re
from dataclasses import replace
from uuid import UUID

import pytest
from compile_fixtures import DESK, SCREENER_FIELDS, SCREENER_FLOW, bilingual_inputs, bilingual_persona

from kahiye.compiler import compile_call
from kahiye.contracts import CalleeContext, CompiledCall, PersonaConfig
from kahiye.contracts.callsetup import CalleeCandidate

SENTINEL = re.compile(r"SENTINEL_[A-Z]+_\d")
CONTEXT = (
    "Caller {{ contact.name }} ({{ contact.external_id }}), plan {{ contact.attributes.plan }},"
    " note {{ vars.note }}, lookup {{ lookup.outcome }}."
)
FLOW = SCREENER_FLOW | {
    "nodes": SCREENER_FLOW["nodes"]
    | {"details": SCREENER_FLOW["nodes"]["details"] | {"instructions": "Confirm plan {{ contact.attributes.plan }}."}}
}
P2 = {
    "display_name": "Mitra",
    "tone": "Cheerful and quick.",
    "greeting_style": {"hi-IN": "Namaste, boliye.", "en-IN": "Hello, go ahead."},
    "address_style": "first_name",
    "honorifics": {},
    "voice_by_language": {"hi-IN": {"speaker": "advait"}, "en-IN": {"speaker": "advait", "pace": 1.2}},
}
CANDIDATES = [
    CalleeCandidate(
        contact_id=UUID(int=n),
        external_id=f"SENTINEL_EXT_{n}",
        name=f"{first} SENTINEL_NAME_{n}",
        first_name=first,
        attributes={"plan": f"SENTINEL_ATTR_{n}"},
    )
    for n, first in ((1, "Asha"), (2, "Ravi"))
]
MATRIX = list(
    itertools.product(
        ("simple", "flow"),
        ("p1", "p2"),
        ("known", "unknown", "ambiguous"),
        ("hi-IN", "en-IN"),
        ("matched", "timeout"),
        (True, False),
    )
)


def cell_id(cell: tuple) -> str:
    mode, persona, callee, locale, lookup, recording = cell
    return f"{mode}-{persona}-{callee}-{locale.replace('-', '_')}-{lookup}-rec_{'on' if recording else 'off'}"


def callee(kind: str, lookup: str) -> CalleeContext:
    payload: dict = {"lookup_outcome": lookup, "variables": {"note": "SENTINEL_VAR_1"}}
    if kind != "unknown":
        payload["source"] = "lookup" if lookup == "matched" else "upload"
    if kind == "ambiguous":
        payload |= {"ambiguous": True, "candidates": [candidate.model_dump() for candidate in CANDIDATES]}
    if kind == "known":
        payload |= CANDIDATES[0].model_dump(exclude={"language"})
    return CalleeContext.model_validate(payload)


def compile_cell(cell: tuple) -> CompiledCall:
    mode, persona, kind, locale, lookup, recording = cell
    fields = {
        "post_identity_context": CONTEXT,
        "memory": {"read": True},
        "variables": [{"key": "note", "type": "string", "default": "none"}],
        "languages": {"default": locale, "allowed": ["hi-IN", "en-IN"], "code_switch": "none"},
        "tools": {"builtins": {"transfer_to_human": True, "switch_language": True}},
        "transfer": {"targets": [DESK]},
    }
    if mode == "flow":
        fields |= {"mode": "flow", "flow": FLOW, "fields": SCREENER_FIELDS}
    inputs = replace(
        bilingual_inputs(**fields),
        callee=callee(kind, lookup),
        recording_default="on" if recording else "off",
    )
    if persona == "p2":
        inputs = replace(inputs, persona=PersonaConfig.model_validate(bilingual_persona().model_dump(mode="json") | P2))
    return compile_call(inputs)


def projection(compiled: CompiledCall) -> dict:
    return {
        "language": compiled.language.model_dump(mode="json"),
        "opener": compiled.fixed_texts[compiled.language.pinned]["disclosure"].text,
        "role_message": compiled.flow.role_message,
        "initial_node": compiled.flow.initial_node,
        "nodes": {
            name: {
                "pre_identity": node.pre_identity,
                "task_messages": [f"{message.role}: {message.content}" for message in node.task_messages],
                "functions": [f.model_dump(mode="json") for f in node.functions],
            }
            for name, node in compiled.flow.nodes.items()
        },
        "tools": [tool.model_dump(mode="json") for tool in compiled.tools],
        "fixed_texts": {
            locale: {key: text.text for key, text in texts.items()} for locale, texts in compiled.fixed_texts.items()
        },
        "policies": compiled.policies.model_dump(mode="json"),
    }


def test_matrix_has_96_cells():
    assert len(MATRIX) == len({cell_id(cell) for cell in MATRIX}) == 96
    assert cell_id(MATRIX[-1]) == "flow-p2-ambiguous-en_IN-timeout-rec_off"


@pytest.mark.parametrize("cell", MATRIX, ids=cell_id)
def test_sentinel_callee_values_never_reach_pre_identity_text(cell):
    compiled = compile_cell(cell)
    pre_identity = [compiled.flow.role_message] + [
        node.model_dump_json() for node in compiled.flow.nodes.values() if node.pre_identity
    ]
    assert [SENTINEL.findall(text) for text in pre_identity if SENTINEL.search(text)] == []
    found = set(SENTINEL.findall(compiled.model_dump_json()))
    if cell[2] == "unknown":
        assert found == set()
    else:
        assert {"SENTINEL_ATTR_1", "SENTINEL_NAME_1", "SENTINEL_EXT_1", "SENTINEL_VAR_1"} <= found


@pytest.mark.parametrize("cell", MATRIX, ids=cell_id)
def test_snapshot_matrix(cell, snapshot):
    assert projection(compile_cell(cell)) == snapshot
