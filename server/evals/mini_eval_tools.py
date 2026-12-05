"""Eval-only tools for the mini eval: the 1c end_call schema plus stubs named after the spec's built-ins.

The real opt_out, escalate, transfer_to_human and schedule_callback arrive with sub-projects 3 and 6; these stubs
only let the Sonnet thinking A/B see whether a model calls the right tool with the right arguments.
"""

from typing import Any

from pipecat.flows import FlowArgs, FlowFunctionHandler, FlowManager, FlowsFunctionSchema

CALLS: list[tuple[str, dict[str, Any]]] = []


def recorder(name: str) -> FlowFunctionHandler:
    async def handler(args: FlowArgs, flow_manager: FlowManager) -> tuple[dict[str, Any], None]:
        CALLS.append((name, dict(args)))
        return {"ok": True}, None

    return handler


def tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> FlowsFunctionSchema:
    return FlowsFunctionSchema(
        name=name, description=description, properties=properties, required=required, handler=recorder(name)
    )


EVAL_TOOLS = [
    tool(
        "end_call",
        "End the call. The platform then says goodbye and hangs up.",
        {
            "reason": {"type": "string", "enum": ["goals_met", "callee_request", "wrong_number", "other"]},
            "note": {"type": "string", "maxLength": 200},
        },
        ["reason"],
    ),
    tool("opt_out", "The caller asks not to be called again. Records the request and ends the call politely.", {}, []),
    tool(
        "escalate",
        "The caller describes an emergency, is in distress or demands a supervisor. Alerts a human right away.",
        {"reason": {"type": "string", "enum": ["emergency", "distress", "complaint", "other"]}},
        ["reason"],
    ),
    tool("transfer_to_human", "The caller asks to speak to a person. Transfers the call to a human.", {}, []),
    tool(
        "schedule_callback",
        "The caller asks to be called back later. Books a callback at the time they asked for.",
        {"when": {"type": "string", "description": "the time the caller asked for, in their own words"}},
        ["when"],
    ),
]
