import asyncio
import base64
from contextlib import asynccontextmanager
from functools import partial

import procrastinate
import pytest
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr
from typer.testing import CliRunner

import kahiye.cli
import kahiye.jobs.worker
from kahiye.audio import SarvamSpeech
from kahiye.core.settings import Settings, SettingsError
from kahiye.jobs import PROCRASTINATE_POOL_SIZE
from kahiye.jobs import app as jobs_app
from kahiye.jobs.deps import JobDeps
from kahiye.jobs.worker import URGENT_QUEUES, WORKER_QUEUES, run_worker

runner = CliRunner()
KEY = base64.b64encode(bytes(range(32))).decode()
DSN = "postgresql://app_rw:app_rw_test@127.0.0.1:55432/kahiye"
TEST_WORKER = {
    "KAHIYE_ENV": "test",
    "KAHIYE_DATABASE_URL": DSN,
    "KAHIYE_TOKEN_KEY_1": KEY,
    "KAHIYE_PHONE_HMAC_KEY": KEY,
    "KAHIYE_DEV_KMS_KEY": KEY,
    "KAHIYE_S3_ENDPOINT_URL": "http://127.0.0.1:9000",
    "AWS_ACCESS_KEY_ID": "minioadmin",
    "AWS_SECRET_ACCESS_KEY": "minioadmin",
}


@pytest.fixture
def worker_calls(monkeypatch):
    calls: list[Settings] = []

    async def fake_run_worker(settings: Settings) -> None:
        calls.append(settings)

    monkeypatch.setattr(kahiye.cli, "run_worker", fake_run_worker)
    return calls


def test_serve_worker_refuses_missing_settings(worker_calls):
    result = runner.invoke(kahiye.cli.app, ["serve", "--role", "worker"], env={"KAHIYE_ENV": "test"})
    assert result.exit_code == 1
    assert "KAHIYE_DATABASE_URL" in result.stderr
    assert worker_calls == []


def test_serve_worker_runs_the_worker(worker_calls):
    result = runner.invoke(kahiye.cli.app, ["serve", "--role", "worker"], env=TEST_WORKER)
    assert result.exit_code == 0, result.output
    [settings] = worker_calls
    assert isinstance(settings, Settings)
    assert settings.env == "test"


def test_serve_worker_reports_an_unreachable_database_on_one_line(monkeypatch):
    monkeypatch.setattr(kahiye.jobs.worker, "AsyncConnectionPool", partial(AsyncConnectionPool, timeout=1))
    monkeypatch.setattr(kahiye.jobs.worker, "app", procrastinate.App(connector=procrastinate.PsycopgConnector()))
    env = {**TEST_WORKER, "KAHIYE_DATABASE_URL": "postgresql://app_rw:unused@127.0.0.1:9/kahiye"}
    result = runner.invoke(kahiye.cli.app, ["serve", "--role", "worker"], env=env)
    assert result.exit_code == 1
    assert result.stderr.splitlines()[-1] == "couldn't get a connection after 1.00 sec"
    assert isinstance(result.exception, SystemExit)
    assert "unused" not in result.stderr


async def test_run_worker_uses_a_five_connection_pool_and_a_60s_graceful_stop(monkeypatch):
    calls = {}

    class RecordingPool:
        def __init__(self, **kwargs):
            calls["pool"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            calls["pool_closed"] = True

    @asynccontextmanager
    async def open_async(pool):
        calls["opened_with"] = pool
        yield jobs_app
        calls["app_closed"] = True

    async def run_worker_async(**kwargs):
        calls.setdefault("runs", []).append(kwargs)
        await asyncio.sleep(0)

    monkeypatch.setattr(kahiye.jobs.worker, "AsyncConnectionPool", RecordingPool)
    monkeypatch.setattr(jobs_app, "open_async", open_async)
    monkeypatch.setattr(jobs_app, "run_worker_async", run_worker_async)

    await run_worker(Settings(env="test", database_url=SecretStr(DSN), dev_kms_key=SecretStr(KEY)))

    assert PROCRASTINATE_POOL_SIZE == 5
    assert calls["pool"] == {
        "conninfo": DSN,
        "max_size": 5,
        "open": False,
        "check": AsyncConnectionPool.check_connection,
    }
    assert isinstance(calls["opened_with"], RecordingPool)
    main, urgent = calls["runs"]
    deps = main.pop("additional_context")["deps"]
    assert urgent.pop("additional_context")["deps"] is deps
    assert main == {"queues": list(WORKER_QUEUES), "shutdown_graceful_timeout": 60}
    assert urgent == {
        "queues": ["urgent"],
        "name": "urgent",
        "install_signal_handlers": False,
        "shutdown_graceful_timeout": 60,
    }
    assert (set(WORKER_QUEUES), URGENT_QUEUES) == (
        {t.queue for t in jobs_app.tasks.values()} - {"builtin"},
        ("urgent",),
    )
    assert calls["app_closed"] and calls["pool_closed"]
    assert isinstance(deps, JobDeps) and deps.jobs is jobs_app
    assert isinstance(deps.speech, SarvamSpeech) and deps.http.is_closed
    assert deps.safe_http.http is deps.http


async def test_run_worker_refuses_a_missing_database_url():
    with pytest.raises(SettingsError, match="KAHIYE_DATABASE_URL"):
        await run_worker(Settings(env="test"))
