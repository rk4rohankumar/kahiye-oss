import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from psycopg import sql
from psycopg.types.json import Jsonb
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.community.postgres import PostgresContainer

import kahiye.engine.session
from kahiye.core.bootstrap import bootstrap_db
from kahiye.core.db import create_engine
from kahiye.core.migrate import alembic_config
from kahiye.core.settings import Settings

HERE = Path(__file__).parent
DSN_FIELDS = ("database_url", "auth_database_url", "migrate_database_url", "bootstrap_database_url")
KEPT_TABLES = ["turn_profiles", "platform_settings"]
PROCRASTINATE_TABLES = (
    "procrastinate_jobs",
    "procrastinate_events",
    "procrastinate_periodic_defers",
    "procrastinate_workers",
)


@dataclass(frozen=True)
class PgStack:
    superuser_dsn: str
    settings: Settings
    app_rw_dsn: str
    owner_dsn: str
    app_auth_dsn: str


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if HERE in item.path.parents:
            item.add_marker(pytest.mark.db)


@pytest.fixture(scope="session", autouse=True)
def bounded_finish() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(kahiye.engine.session, "OUTAGE_LIMIT_S", 2.0)
        yield


def call_task(task: asyncio.Task[Any]) -> bool:
    code = getattr(task.get_coro(), "cr_code", None)
    return code is not None and ("/pipecat/" in code.co_filename or "/kahiye/engine/" in code.co_filename)


@pytest.fixture(autouse=True)
async def no_leftover_call() -> AsyncIterator[None]:
    yield
    async with asyncio.timeout(10):
        while leftover := {task for task in asyncio.all_tasks() if call_task(task)}:
            for task in leftover:
                task.cancel()
            await asyncio.wait(leftover, timeout=0.5)


@pytest.fixture(scope="session")
def pg() -> Iterator[PgStack]:
    image = PostgresContainer(
        "postgres:17-alpine", username="postgres", password="postgres", dbname="postgres", driver=None
    )
    with image as container:
        address = f"{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"

        def dsn(user: str, password: str, db: str = "kahiye") -> str:
            return f"postgresql://{user}:{password}@{address}/{db}"

        settings = Settings.model_validate(
            {
                "env": "test",
                "database_url": dsn("app_rw", "app_rw_test"),
                "auth_database_url": dsn("app_auth", "app_auth_test"),
                "migrate_database_url": dsn("app_owner", "app_owner_test"),
                "bootstrap_database_url": dsn("postgres", "postgres", "postgres"),
            }
        )
        bootstrap_db(settings)
        owner = dsn("app_owner", "app_owner_test")
        command.upgrade(alembic_config(owner), "head")
        yield PgStack(
            dsn("postgres", "postgres"), settings, dsn("app_rw", "app_rw_test"), owner, dsn("app_auth", "app_auth_test")
        )


@pytest.fixture(scope="session")
async def rw_engine(pg: PgStack) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(pg.app_rw_dsn)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def auth_engine(pg: PgStack) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(pg.app_auth_dsn)
    yield engine
    await engine.dispose()


@pytest.fixture
def cli_env(pg: PgStack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAHIYE_ENV", "test")
    for field in DSN_FIELDS:
        monkeypatch.setenv(f"KAHIYE_{field.upper()}", getattr(pg.settings, field).get_secret_value())


@pytest.fixture(scope="session")
def platform_settings_seed(pg: PgStack) -> dict[str, Any]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(seed,)] = conn.execute("select to_jsonb(p) from app.platform_settings p").fetchall()
    return seed


@pytest.fixture(autouse=True)
def clean_db(pg: PgStack, platform_settings_seed: dict[str, Any]) -> None:
    with psycopg.connect(pg.superuser_dsn, autocommit=True) as conn:
        app_tables = conn.execute(
            "select tablename from pg_tables where schemaname = 'app' and tablename <> all(%s)", (KEPT_TABLES,)
        ).fetchall()
        tables = [sql.Identifier("app", name) for (name,) in app_tables]
        tables += [sql.Identifier("public", name) for name in PROCRASTINATE_TABLES]
        conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(sql.SQL(", ").join(tables)))
        conn.execute("DELETE FROM app.platform_settings")
        conn.execute(
            "INSERT INTO app.platform_settings SELECT * FROM jsonb_populate_record(NULL::app.platform_settings, %s)",
            (Jsonb(platform_settings_seed),),
        )
