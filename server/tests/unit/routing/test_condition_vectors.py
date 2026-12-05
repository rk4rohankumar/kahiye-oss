"""The shared condition vectors (also run by web/tests/unit/routing.test.ts): depth, leaves and validity agree."""

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import TypeAdapter, ValidationError

from kahiye.contracts.routing import Condition, RoutingRule, depth, leaves

VECTORS = Path(__file__).resolve().parents[4] / "contracts/routing/condition-vectors.json"
CASES: list[dict[str, Any]] = json.loads(VECTORS.read_text())["vectors"]
CONDITION: TypeAdapter[Condition] = TypeAdapter(Condition)
AGENT = UUID("0198a000-0000-7000-8000-000000000001")


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_condition_vector(case: dict[str, Any]) -> None:
    cond = CONDITION.validate_python(case["condition"])
    assert depth(cond) == case["depth"]
    assert len(leaves(cond)) == case["leaves"]
    assert CONDITION.dump_python(cond, mode="json") == case["condition"]
    rule = {"name": "r", "conditions": case["condition"], "agent_id": AGENT}
    if case["valid"]:
        RoutingRule.model_validate(rule)
    else:
        with pytest.raises(ValidationError):
            RoutingRule.model_validate(rule)
