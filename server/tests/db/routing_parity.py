"""One comparison for simulator (preview) and live routing decisions, shared by Tasks 12 and 14."""

from typing import Any

from kahiye.contracts import RoutingDecision


def comparable(decision: RoutingDecision | dict[str, Any]) -> dict[str, Any]:
    """The decision minus what legitimately differs between a dry run and a persisted call: lookup latency and
    attempt count, and candidate contact ids (null in a preview until stored, Ruling 15)."""
    data = decision.model_dump(mode="json") if isinstance(decision, RoutingDecision) else dict(decision)
    if data.get("lookup") is not None:
        data["lookup"] = {k: v for k, v in data["lookup"].items() if k not in ("latency_ms", "attempt")}
    if data.get("candidates"):
        data["candidates"] = [{k: v for k, v in c.items() if k != "contact_id"} for c in data["candidates"]]
    return data
