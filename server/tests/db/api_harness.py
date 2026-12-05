import asyncio
import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import procrastinate
import pytest
from engine_harness import KEY, engine_settings
from factories import insert_membership, insert_user
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.api.app import create_app
from kahiye.api.deps import ApiDeps
from kahiye.api.permissions import Role
from kahiye.api.session import cookie_names, csrf_key
from kahiye.audio.speech import FakeSpeech, Speech
from kahiye.auth.passwords import hash_password
from kahiye.auth.sessions import create_session
from kahiye.auth.tokens import csrf_token
from kahiye.callee.breaker import Breakers
from kahiye.callee.lookup import LookupClient
from kahiye.core.anchoring import IpRanges, Resolver
from kahiye.core.email import Email, EmailBackend
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms, LocalKms
from kahiye.core.safe_http import Resolver as SafeResolver
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage

NOW = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
TEST_PASSWORD = "correct horse battery 42"
CSRF_KEY = base64.b64encode(bytes(range(1, 33))).decode()


@pytest.fixture(scope="session")
def password_hash() -> str:
    return asyncio.run(hash_password(TEST_PASSWORD))


class RecordingEmail:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    def send(self, email: Email) -> None:
        self.sent.append(email)


async def no_dns(host: str) -> list[str]:
    raise AssertionError(f"a test reached DNS for {host}; pass resolve= to make_api_deps")


async def no_safe_dns(host: str, port: int) -> list[str]:
    raise AssertionError(f"a test reached DNS for {host}; pass safe_resolve= to make_api_deps")


class ApiClient(httpx.AsyncClient):
    deps: ApiDeps
    app: FastAPI


def make_api_deps(
    pg: Any,
    rw_engine: AsyncEngine,
    auth_engine: AsyncEngine,
    jobs: procrastinate.App,
    *,
    settings: Settings | None = None,
    clock=lambda: NOW,
    email: EmailBackend | None = None,
    speech: Speech | None = None,
    http: httpx.AsyncClient | None = None,
    kms: Kms | None = None,
    ip_ranges: IpRanges | None = None,
    resolve: Resolver = no_dns,
    safe_resolve: SafeResolver = no_safe_dns,
) -> ApiDeps:
    settings = settings or engine_settings(pg, csrf_key=CSRF_KEY, auth_database_url=pg.app_auth_dsn)
    http = http or httpx.AsyncClient()
    kms = kms or LocalKms(base64.b64decode(KEY))
    safe_http = SafeHttp(http, resolver=safe_resolve)
    return ApiDeps(
        settings,
        rw_engine,
        jobs,
        auth_engine,
        email or RecordingEmail(),
        Storage(settings),
        speech or FakeSpeech(),
        http,
        kms,
        ip_ranges or IpRanges(http),
        safe_http,
        LookupClient(safe_http, kms, Breakers()),
        clock=clock,
        resolve=resolve,
    )


def api_client(deps: ApiDeps) -> ApiClient:
    app = create_app(deps.settings, deps=deps)
    client = ApiClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8000")
    client.deps, client.app = deps, app
    return client


@dataclass(frozen=True)
class Browser:
    cookies: dict[str, str]
    csrf: str
    tenant_id: UUID | None
    user_id: UUID
    session_id: UUID

    def headers(self, unsafe: bool) -> dict[str, str]:
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        if self.tenant_id is not None:
            headers["X-Kahiye-Tenant"] = str(self.tenant_id)
        if unsafe:
            headers["X-Kahiye-CSRF"] = self.csrf
        return headers


async def sign_in(
    client: ApiClient,
    auth_engine: AsyncEngine,
    rw_engine: AsyncEngine,
    *,
    email: str,
    role: Role | None,
    tenant_id: UUID | None,
    platform_admin: bool = False,
) -> Browser:
    deps = client.deps
    user_id = await insert_user(auth_engine, email=email, is_platform_admin=platform_admin)
    if role is not None and tenant_id is not None:
        await insert_membership(rw_engine, tenant_id, user_id, role)
    async with auth_engine.begin() as conn:
        session = await create_session(conn, user_id, ip="127.0.0.1", user_agent="tests", now=deps.clock())
    session_cookie, csrf_cookie = cookie_names(deps.settings)
    csrf = csrf_token(csrf_key(deps.settings), session.id)
    return Browser({session_cookie: session.token, csrf_cookie: csrf}, csrf, tenant_id, user_id, session.id)


def unique(prefix: str) -> str:
    return f"{prefix}-{new_id().hex[-10:]}"
