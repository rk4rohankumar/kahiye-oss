import logging
import os
import sys
from collections.abc import Iterator

import pytest
import structlog
from loguru import logger as loguru_logger
from testcontainers.community.minio import MinioContainer

import kahiye.core.settings

os.environ.setdefault("TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE", "/var/run/docker.sock")

SCRUBBED = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
AWS_ISOLATION = {
    "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    "AWS_CONFIG_FILE": os.devnull,
    "AWS_EC2_METADATA_DISABLED": "true",
}
CONFIGURED_LOGGERS = ("uvicorn", "uvicorn.access", "procrastinate", "alembic")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("KAHIYE_") or name in SCRUBBED:
            monkeypatch.delenv(name)
    for name, value in AWS_ISOLATION.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kahiye.core.settings, "ENV_FILE", None)


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    yield
    structlog.reset_defaults()
    loguru_logger.remove()
    loguru_logger.add(sys.stderr)
    for name in CONFIGURED_LOGGERS:
        stdlib = logging.getLogger(name)
        stdlib.handlers.clear()
        stdlib.propagate = True
        stdlib.setLevel(logging.NOTSET)


@pytest.fixture(scope="session")
def minio() -> Iterator[dict[str, str]]:
    with MinioContainer(image="pgsty/minio:RELEASE.2026-08-04T00-00-00Z") as container:
        yield container.get_config()
