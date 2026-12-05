"""Create or update the example persona and agents through the config API, then publish them.

    KAHIYE_API_URL=http://127.0.0.1:8000 KAHIYE_API_KEY=kh_... uv run python ../examples/agents/publish.py \
        [--transfer-e164 +91...] [--urgent-e164 +91...]

The JSON files hold fixture numbers only; real numbers are given on the command line and never written to disk.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).parent
AGENTS = ("checkin.json", "screener.json")


class ApiFailure(Exception):
    pass


def load(name: str) -> dict[str, Any]:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def with_targets(config: dict[str, Any], transfer: str | None, urgent: str | None) -> dict[str, Any]:
    targets = [
        target | {"e164": (urgent if target.get("urgent") else transfer) or target["e164"]}
        for target in config.get("transfer", {}).get("targets", [])
    ]
    return config | {"transfer": {"targets": targets}} if targets else config


def call(client: httpx.Client, method: str, path: str, **kwargs: Any) -> Any:
    response = client.request(method, path, **kwargs)
    if response.is_success:
        return response.json()
    body: dict[str, Any]
    try:
        body = response.json()
    except ValueError:
        body = {"code": f"http_{response.status_code}", "message": response.text[:200]}
    errors = "".join(f"\n  {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in body.get("errors", []))
    raise ApiFailure(f"{body.get('code')}: {body.get('message')}{errors}")


def publish(client: httpx.Client, plural: str, item: dict[str, Any]) -> dict[str, Any]:
    existing = {row["slug"]: row for row in call(client, "GET", f"/v1/{plural}")}
    if (row := existing.get(item["slug"])) is None:
        row = call(client, "POST", f"/v1/{plural}", json=item)
    else:
        headers = {"If-Match": str(row["revision"])}
        row = call(client, "PUT", f"/v1/{plural}/{row['id']}/draft", json={"config": item["config"]}, headers=headers)
    result = call(client, "POST", f"/v1/{plural}/{row['id']}/publish", headers={"If-Match": str(row["revision"])})
    print(f"{item['slug']} v{result['version_no']} {result['config_hash']}")
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or update and publish the example persona and agents.")
    parser.add_argument("--transfer-e164", help="Replace the front-desk fixture number for this run only")
    parser.add_argument("--urgent-e164", help="Replace the urgent-line fixture number for this run only")
    args = parser.parse_args(argv)
    url, key = os.environ.get("KAHIYE_API_URL"), os.environ.get("KAHIYE_API_KEY")
    if not url or not key:
        print("set KAHIYE_API_URL and KAHIYE_API_KEY", file=sys.stderr)
        return 2
    try:
        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {key}"}, timeout=30.0) as client:
            persona = publish(client, "personas", load("persona.json"))
            for name in AGENTS:
                item = load(name)
                config = with_targets(item["config"], args.transfer_e164, args.urgent_e164)
                publish(client, "agents", item | {"config": config | {"default_persona_id": persona["id"]}})
    except ApiFailure as err:
        print(err, file=sys.stderr)
        return 1
    except httpx.HTTPError as err:
        print(f"request failed: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
