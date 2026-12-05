import json
from pathlib import Path

from typer.testing import CliRunner

from kahiye.api.openapi_export import openapi_document
from kahiye.cli import app
from kahiye.contracts.lookup import LOOKUP_VERSION
from kahiye.contracts.schemas_export import EXPORTED, REPO_ROOT, schema_documents

CONTRACTS = REPO_ROOT / "contracts"


def test_exported_files_match_the_models() -> None:
    documents = schema_documents()
    assert set(documents) == {f"{name}.json" for name in EXPORTED} | {"lookup.v1.json"}
    on_disk = {p.name: p.read_text(encoding="utf-8") for p in (CONTRACTS / "schemas").glob("*.json")}
    assert documents == on_disk


def test_lookup_v1_document_has_request_and_response() -> None:
    document = json.loads(schema_documents()["lookup.v1.json"])
    assert document["title"] == "lookup.v1"
    assert document["version"] == LOOKUP_VERSION == "2026-10-01"
    assert document["request"]["title"] == "LookupRequest"
    assert document["response"]["title"] == "LookupResponse"
    assert "from" in document["request"]["$defs"]["LookupCall"]["properties"]
    assert document["response"]["properties"]["candidates"]["anyOf"][0]["maxItems"] == 3


def test_openapi_matches_the_checked_in_document() -> None:
    assert openapi_document() == (CONTRACTS / "openapi.json").read_text(encoding="utf-8")


def test_openapi_has_no_api_mount_paths() -> None:
    paths = json.loads(openapi_document())["paths"]
    assert paths
    assert all(path.startswith("/v1/") or path == "/live" for path in paths)
    assert not any(path.startswith("/api/") for path in paths)


def test_export_is_deterministic(tmp_path: Path) -> None:
    runner = CliRunner()
    for run in ("a", "b"):
        result = runner.invoke(app, ["schemas", "export", "--root", str(tmp_path / run)])
        assert result.exit_code == 0, result.output
    first = {p.relative_to(tmp_path / "a"): p.read_bytes() for p in (tmp_path / "a").rglob("*.json")}
    second = {p.relative_to(tmp_path / "b"): p.read_bytes() for p in (tmp_path / "b").rglob("*.json")}
    assert first == second
    assert len(first) == len(EXPORTED) + 2
    assert first[Path("contracts/openapi.json")] == openapi_document().encode()
