import base64
import json
import logging
from uuid import UUID

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import kahiye.cli
from kahiye.cli import app
from kahiye.core.logging import LOG_CONFIG
from kahiye.core.settings import Settings

runner = CliRunner()
KEY = base64.b64encode(bytes(range(32))).decode()
DEV_API = {
    "KAHIYE_ENV": "dev",
    "KAHIYE_VOICE_BASE_URL": "https://voice.example.test",
    "KAHIYE_DATABASE_URL": "postgresql://app_rw:app_rw_test@127.0.0.1:55432/kahiye",
    "KAHIYE_AUTH_DATABASE_URL": "postgresql://app_auth:app_auth_test@127.0.0.1:55432/kahiye",
    "KAHIYE_TOKEN_KEY_1": KEY,
    "KAHIYE_PHONE_HMAC_KEY": KEY,
    "KAHIYE_CSRF_KEY": KEY,
    "KAHIYE_DEV_KMS_KEY": KEY,
    "KAHIYE_S3_ENDPOINT_URL": "http://127.0.0.1:9000",
    "AWS_ACCESS_KEY_ID": "minioadmin",
    "AWS_SECRET_ACCESS_KEY": "minioadmin",
}
STAGING_API = {
    "KAHIYE_ENV": "staging",
    "KAHIYE_BASE_DOMAIN": "example.test",
    "KAHIYE_DATABASE_URL": "postgresql://app_rw:app_rw_test@127.0.0.1:55432/kahiye",
    "KAHIYE_AUTH_DATABASE_URL": "postgresql://app_auth:app_auth_test@127.0.0.1:55432/kahiye",
    "KAHIYE_TOKEN_KEY_1": KEY,
    "KAHIYE_PHONE_HMAC_KEY": KEY,
    "KAHIYE_CSRF_KEY": KEY,
    "KAHIYE_KMS_KEY_ID": "alias/kahiye-test",
    "KAHIYE_SENTRY_DSN": "https://public@sentry.example.test/1",
}


@pytest.fixture
def uvicorn_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append({"app": app, **kwargs}))
    return calls


def test_help_needs_no_settings():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "serve" in result.output


@pytest.mark.parametrize("args", [["bogus"], ["serve"], ["serve", "--role", "bogus"]])
def test_usage_errors_exit_2(args):
    assert runner.invoke(app, args).exit_code == 2


def test_serve_refuses_missing_settings_with_exit_1(uvicorn_calls):
    result = runner.invoke(app, ["serve", "--role", "api"], env={"KAHIYE_ENV": "dev"})
    assert result.exit_code == 1
    assert "KAHIYE_DATABASE_URL" in result.stderr
    assert "KAHIYE_VOICE_BASE_URL" in result.stderr
    assert uvicorn_calls == []


def test_serve_reports_each_invalid_setting_on_one_line(uvicorn_calls):
    result = runner.invoke(app, ["serve", "--role", "api"], env={**DEV_API, "KAHIYE_CSRF_KEY": "c2hvcnQ="})
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["csrf_key: Value error, must be base64 of exactly 32 bytes"]
    result = runner.invoke(app, ["serve", "--role", "api"])
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["settings: Value error, KAHIYE_ENV must be dev, test, staging or prod"]
    assert uvicorn_calls == []


def test_serve_api_runs_uvicorn_on_loopback_in_dev(uvicorn_calls):
    result = runner.invoke(app, ["serve", "--role", "api"], env=DEV_API)
    assert result.exit_code == 0, result.output
    [call] = uvicorn_calls
    assert (call["host"], call["port"], call["log_config"]) == ("127.0.0.1", 8000, LOG_CONFIG)
    assert TestClient(call["app"]).get("/live").json() == {"status": "ok"}


def test_serve_api_binds_all_interfaces_in_staging(uvicorn_calls):
    result = runner.invoke(app, ["serve", "--role", "api"], env=STAGING_API)
    assert result.exit_code == 0, result.output
    [call] = uvicorn_calls
    assert (call["host"], call["port"]) == ("0.0.0.0", 8000)


def test_serve_engine_uses_engine_bind_and_port(uvicorn_calls):
    env = {**DEV_API, "KAHIYE_REPLICA_ID": "local", "KAHIYE_ENGINE_BIND": "0.0.0.0", "KAHIYE_ENGINE_PORT": "8102"}
    result = runner.invoke(app, ["serve", "--role", "engine"], env=env)
    assert result.exit_code == 0, result.output
    [call] = uvicorn_calls
    assert (call["host"], call["port"], call["log_config"]) == ("0.0.0.0", 8102, LOG_CONFIG)
    assert TestClient(call["app"]).get("/live").json() == {"status": "ok", "replica": "local"}


def test_serve_worker_routes_job_logs_through_the_json_handler(monkeypatch):
    async def fake_run_worker(settings: Settings) -> None:
        logging.getLogger("procrastinate").info("deferred postcall for %s", "919000000002")

    monkeypatch.setattr(kahiye.cli, "run_worker", fake_run_worker)
    result = runner.invoke(app, ["serve", "--role", "worker"], env=DEV_API)
    assert result.exit_code == 0, result.output
    line = json.loads(result.stdout)
    assert (line["event"], line["level"]) == ("deferred postcall for +91XXXXXX0002", "info")


def test_bootstrap_db_refuses_without_database_urls():
    result = runner.invoke(app, ["bootstrap-db"], env={"KAHIYE_ENV": "test"})
    assert result.exit_code == 1
    assert result.stderr == (
        "missing settings: KAHIYE_BOOTSTRAP_DATABASE_URL, KAHIYE_MIGRATE_DATABASE_URL,"
        " KAHIYE_DATABASE_URL, KAHIYE_AUTH_DATABASE_URL\n"
    )


def test_bootstrap_db_reports_an_unreachable_server_without_a_traceback():
    closed = {
        "KAHIYE_ENV": "test",
        "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye",
        "KAHIYE_AUTH_DATABASE_URL": "postgresql://app_auth:unused@127.0.0.1:9/kahiye",
        "KAHIYE_MIGRATE_DATABASE_URL": "postgresql://app_owner:unused@127.0.0.1:9/kahiye",
        "KAHIYE_BOOTSTRAP_DATABASE_URL": "postgresql://postgres:unused@127.0.0.1:9/postgres",
    }
    result = runner.invoke(app, ["bootstrap-db"], env=closed)
    assert result.exit_code == 1
    assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
    assert "unused" not in result.stderr


def test_migrate_refuses_without_migrate_url():
    result = runner.invoke(app, ["migrate"], env={"KAHIYE_ENV": "test"})
    assert result.exit_code == 1
    assert result.stderr == "missing settings: KAHIYE_MIGRATE_DATABASE_URL\n"


def test_migrate_reports_an_unknown_revision_on_one_line():
    env = {"KAHIYE_ENV": "test", "KAHIYE_MIGRATE_DATABASE_URL": "postgresql://app_owner:unused@127.0.0.1:9/kahiye"}
    result = runner.invoke(app, ["migrate", "--to", "nope"], env=env)
    assert result.exit_code == 1
    assert result.stderr == "Can't locate revision identified by 'nope'\n"


def test_migrate_reports_an_unreachable_server_without_a_traceback():
    env = {"KAHIYE_ENV": "test", "KAHIYE_MIGRATE_DATABASE_URL": "postgresql://app_owner:unused@127.0.0.1:9/kahiye"}
    result = runner.invoke(app, ["migrate"], env=env)
    assert result.exit_code == 1
    assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed')
    assert "unused" not in result.stderr


DB_COMMANDS = (
    ["platform-settings", "show"],
    ["platform-settings", "set", "engine_default_cap", "8"],
    ["platform-settings", "allowlist", "add", "voice.example.test", "--adr", "0001"],
    ["platform-settings", "allowlist", "remove", "voice.example.test"],
    ["api-keys", "create", "--tenant", "acme", "--name", "ci", "--scopes", "read"],
    ["api-keys", "revoke", "--prefix", "000000000000"],
)


def test_platform_settings_and_api_keys_refuse_without_database_url():
    for args in DB_COMMANDS:
        result = runner.invoke(app, args, env={"KAHIYE_ENV": "test"})
        assert result.exit_code == 1, args
        assert result.stderr == "missing settings: KAHIYE_DATABASE_URL\n", args


def test_platform_settings_and_api_keys_report_an_unreachable_server_without_a_traceback():
    env = {"KAHIYE_ENV": "test", "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}
    for args in DB_COMMANDS:
        result = runner.invoke(app, args, env=env)
        assert result.exit_code == 1, args
        assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed'), args
        assert "unused" not in result.stderr


def test_faults_and_turn_profile_set_report_a_closed_port():
    env = {"KAHIYE_ENV": "test", "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}
    for args in (
        ["faults", "set", "--number", "+919000000001", '{"stt_fail_after_s": 20}'],
        ["turn-profile", "set", "--number", "+919000000001", "--clear"],
    ):
        result = runner.invoke(app, args, env=env)
        assert result.exit_code == 1, args
        assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed'), args
        assert "unused" not in result.stderr


def test_turn_report_and_profile_export_report_a_closed_port():
    env = {"KAHIYE_ENV": "test", "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}
    for args in (
        ["turn-report", "--tenant", "demo", "--since", "2026-10-06"],
        ["turn-profile", "export", "--tenant", "demo", "--call", "00000000-0000-4000-8000-000000000001", "--name", "x"],
    ):
        result = runner.invoke(app, args, env=env)
        assert result.exit_code == 1, args
        assert result.stderr.startswith('connection failed: connection to server at "127.0.0.1", port 9 failed'), args
        assert "unused" not in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["turn-report", "--tenant", "demo", "--since", "06-10-2026"],
        ["turn-profile", "export", "--tenant", "demo", "--call", "not-a-uuid", "--name", "pstn_v1"],
    ],
)
def test_turn_report_and_profile_export_usage_errors_exit_2(args):
    assert runner.invoke(app, args).exit_code == 2


@pytest.fixture
def contract_test_client(monkeypatch):
    def use(asgi_app) -> None:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(asgi_app))
        monkeypatch.setattr(kahiye.cli, "contract_test_http", lambda: client)

    return use


def test_contract_test_cli_exits_nonzero_on_failure(monkeypatch, contract_test_client):
    stub = FastAPI()

    @stub.post("/lookup")
    async def always() -> dict[str, bool]:
        return {"found": False}

    contract_test_client(stub)
    args = ["contract-test", "lookup", "--url", "http://127.0.0.1:8788/lookup", "--secret-stdin", "--local"]
    result = runner.invoke(app, args, input="whsec_test_current\n", env={"KAHIYE_ENV": "test"})
    assert result.exit_code == 1
    lines = result.output.splitlines()
    assert "FAIL bad_signature_rejected: status 200, expected one of 401, 403" in lines
    assert any(line.startswith("PASS unknown_phone_unmatched") for line in lines)


def test_contract_test_cli_passes_against_the_example_server(monkeypatch, contract_test_client):
    import lookup_server

    monkeypatch.setenv("LOOKUP_SIGNING_SECRET", "whsec_test_current")
    contract_test_client(lookup_server.app)
    args = ["contract-test", "lookup", "--url", "http://127.0.0.1:8788/lookup", "--secret-stdin", "--local"]
    result = runner.invoke(app, args, input="whsec_test_current\n", env={"KAHIYE_ENV": "dev"})
    assert result.exit_code == 0, result.output
    assert len([line for line in result.output.splitlines() if line.startswith("PASS ")]) == 8


def test_contract_test_local_is_refused_outside_dev_and_test():
    args = ["contract-test", "lookup", "--url", "http://127.0.0.1:8788/lookup", "--secret-stdin", "--local"]
    result = runner.invoke(app, args, input="whsec_test_current\n", env=STAGING_API)
    assert result.exit_code == 1
    assert "--local is allowed only when KAHIYE_ENV is dev or test" in result.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--url", "https://lookup.example.test/lookup"], "--secret-stdin"),
        (["--url", "https://lookup.example.test/lookup", "--secret-stdin", "--local"], "127.0.0.1"),
        (["--url", "https://127.0.0.1:8788/lookup", "--secret-stdin", "--local"], "127.0.0.1"),
        (["--url", "http://localhost:8788/lookup", "--secret-stdin", "--local"], "127.0.0.1"),
        (["--url", "http://127.0.0.1.example.test/lookup", "--secret-stdin", "--local"], "127.0.0.1"),
        (["--url", "https://lookup.example.test/lookup", "--integration", str(UUID(int=1))], "--tenant"),
        (
            ["--url", "https://lookup.example.test/lookup", "--integration", str(UUID(int=1)), "--tenant", "t"]
            + ["--secret-stdin"],
            "drop --secret-stdin",
        ),
    ],
)
def test_contract_test_usage_errors(args, message):
    result = runner.invoke(
        app, ["contract-test", "lookup", *args], input="whsec_test_current\n", env={"KAHIYE_ENV": "dev"}
    )
    assert result.exit_code == 2
    assert message in result.stderr


def test_contract_test_loopback_without_local_fails_once_with_unsafe_url():
    args = ["contract-test", "lookup", "--url", "http://127.0.0.1:8788/lookup", "--secret-stdin"]
    result = runner.invoke(app, args, input="whsec_test_current\n")
    assert result.exit_code == 1
    assert result.output.splitlines() == ["FAIL unsafe URL: only https URLs are allowed"]
