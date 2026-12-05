"""A reference tenant endpoint for kahiye's lookup.v1 contract (contracts/tenant-integration.md).

LOOKUP_SIGNING_SECRET=whsec_... uv run uvicorn lookup_server:app --app-dir ../examples/lookup-server --port 8788

This file is a standalone sample that tenants copy: it verifies X-Kahiye-Signature itself on purpose instead of
importing kahiye (the same scheme as examples/webhook-sink). The duplication is deliberate.
"""

import hashlib
import hmac
import json
import os
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

TOLERANCE_S = 300
app = FastAPI(title="kahiye example lookup server")

# Placeholder numbers only. +919000000099 is reserved by the conformance suite and must stay unmatched.
DIRECTORY: dict[str, dict[str, Any]] = {
    "+919000000001": {
        "found": True,
        "contact": {"external_id": "demo-1", "name": "Demo One", "attributes": {"segment": "premium"}},
    },
    "+919000000002": {
        "found": True,
        "candidates": [
            {"external_id": "demo-2a", "name": "Demo Two A", "attributes": {}},
            {"external_id": "demo-2b", "name": "Demo Two B", "attributes": {}},
        ],
    },
    "+919000000003": {
        "found": True,
        "contact": {"external_id": "demo-3", "name": "Demo Three"},
        "routing": {"agent": "screener"},
    },
    "+919000000004": {
        "found": True,
        "contact": {"external_id": "demo-4", "name": "Demo Four"},
        "routing": {"agent": "no_such_agent"},
    },
}


def verified(header: str, body: bytes, secrets: list[str], now: int) -> bool:
    pairs = [part.partition("=") for part in header.split(",")]
    stamps = [value for key, _, value in pairs if key == "t"]
    if len(stamps) != 1 or not (stamps[0].isascii() and stamps[0].isdigit()) or abs(now - int(stamps[0])) > TOLERANCE_S:
        return False
    signatures = [value for key, _, value in pairs if key == "v1"]
    for secret in secrets:
        expected = hmac.new(secret.encode(), stamps[0].encode() + b"." + body, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(expected.encode(), signature.encode()) for signature in signatures):
            return True
    return False


@app.post("/")
@app.post("/lookup")
async def lookup(request: Request) -> JSONResponse:
    body = await request.body()
    secrets = [s for s in os.environ.get("LOOKUP_SIGNING_SECRET", "").split(",") if s]
    if not verified(request.headers.get("X-Kahiye-Signature", ""), body, secrets, int(time.time())):
        return JSONResponse({"error": "invalid signature"}, status_code=401)
    try:
        phone = json.loads(body)["contact"]["phone"]
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "not a lookup.v1 request"}, status_code=400)
    return JSONResponse(DIRECTORY.get(phone, {"found": False}))
