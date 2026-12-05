import json
from pathlib import Path

from pydantic import BaseModel

from kahiye.contracts.agent import AgentConfig
from kahiye.contracts.lookup import LOOKUP_VERSION, LookupRequest, LookupResponse
from kahiye.contracts.persona import PersonaConfig
from kahiye.contracts.webhooks import WebhookEvent

EXPORTED: dict[str, type[BaseModel]] = {
    "AgentConfig": AgentConfig,
    "PersonaConfig": PersonaConfig,
    "WebhookEvent": WebhookEvent,
}
REPO_ROOT = Path(__file__).resolve().parents[4]


def dump(document: object) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def lookup_document() -> dict[str, object]:
    return {
        "title": "lookup.v1",
        "version": LOOKUP_VERSION,
        "request": LookupRequest.model_json_schema(by_alias=True),
        "response": LookupResponse.model_json_schema(by_alias=True),
    }


def schema_documents() -> dict[str, str]:
    documents = {f"{name}.json": dump(model.model_json_schema()) for name, model in sorted(EXPORTED.items())}
    return documents | {"lookup.v1.json": dump(lookup_document())}
