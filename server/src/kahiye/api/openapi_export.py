from pathlib import Path

from kahiye.api.app import create_app
from kahiye.contracts.schemas_export import dump, schema_documents
from kahiye.core.settings import Settings


def openapi_document() -> str:
    return dump(create_app(Settings(env="test")).openapi())


def write_all(root: Path) -> list[Path]:
    schemas = root / "contracts" / "schemas"
    schemas.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in schema_documents().items():
        (schemas / name).write_text(text, encoding="utf-8")
        written.append(schemas / name)
    openapi = root / "contracts" / "openapi.json"
    openapi.write_text(openapi_document(), encoding="utf-8")
    return [*written, openapi]
