"""A local sandbox that receives kahiye webhooks, checks X-Kahiye-Signature and logs one JSON line per delivery.

SINK_SIGNING_SECRET=whsec_... uv run uvicorn webhook_sink:app --app-dir ../examples/webhook-sink --port 8787
"""

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request, Response

TOLERANCE_S = 300
app = FastAPI(title="kahiye webhook sink")
seen: set[str] = set()


def verified(header: str, body: bytes, secrets: list[str], now: int) -> bool:
    pairs = [part.partition("=") for part in header.split(",")]
    stamps = [value for key, _, value in pairs if key == "t"]
    if len(stamps) != 1 or not stamps[0].isdigit() or abs(now - int(stamps[0])) > TOLERANCE_S:
        return False
    signatures = [value for key, _, value in pairs if key == "v1"]
    for secret in secrets:
        expected = hmac.new(secret.encode(), stamps[0].encode() + b"." + body, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(expected, signature) for signature in signatures):
            return True
    return False


@app.post("/")
@app.post("/sink")
async def receive(request: Request) -> Response:
    body, received = await request.body(), datetime.now(UTC)
    secrets = [s for s in os.environ.get("SINK_SIGNING_SECRET", "").split(",") if s]
    ok = verified(request.headers.get("X-Kahiye-Signature", ""), body, secrets, int(time.time()))
    event_id = request.headers.get("X-Kahiye-Event-Id", "")
    line: dict[str, Any] = {"event_id": event_id, "verified": ok, "received_at": received.isoformat()}
    if ok:
        event = json.loads(body)
        occurred = datetime.fromisoformat(event["occurred_at"])
        line |= {
            "type": event["type"],
            "attempt": "duplicate" if event_id in seen else "first",
            "occurred_at": event["occurred_at"],
            "lag_ms": round((received - occurred).total_seconds() * 1000),
        }
        seen.add(event_id)
    print(json.dumps(line), flush=True)
    return Response(status_code=200 if ok else 401)
