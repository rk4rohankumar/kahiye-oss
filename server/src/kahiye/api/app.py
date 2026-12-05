import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import structlog
from fastapi import APIRouter, FastAPI

from kahiye.api import (
    api_keys,
    audit,
    auth_routes,
    builder,
    calllog,
    configs,
    contacts,
    integrations,
    members,
    numbers,
    platform,
    routing,
    tenant_settings,
)
from kahiye.api.calls import create_call
from kahiye.api.deps import ApiDeps, open_api_deps
from kahiye.api.errors import install
from kahiye.api.preview import preview_call
from kahiye.api.test_calls import create_test_call
from kahiye.auth import maintenance
from kahiye.core.settings import Settings

PURGE_INTERVAL_S = 24 * 3600.0
logger = structlog.get_logger()


async def purge_loop(deps: ApiDeps, *, interval_s: float = PURGE_INTERVAL_S) -> None:
    while True:
        try:
            counts = await maintenance.purge(deps.auth_db, deps.clock())
            logger.info("auth_purged", **counts)
        except Exception:
            logger.exception("auth_purge_failed")
        await asyncio.sleep(interval_s)


def create_app(settings: Settings, *, deps: ApiDeps | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if deps is not None:
            yield
            return
        async with open_api_deps(settings) as opened:
            app.state.deps = opened
            purging = asyncio.create_task(purge_loop(opened))
            try:
                yield
            finally:
                purging.cancel()
                with suppress(asyncio.CancelledError):
                    await purging

    app = FastAPI(title="kahiye api", lifespan=lifespan)
    app.state.deps = deps
    install(app)
    app.add_middleware(contacts.ImportSizeGuard)
    v1 = APIRouter()
    v1.add_api_route("/calls", create_call, methods=["POST"], status_code=202)
    v1.add_api_route("/test-calls", create_test_call, methods=["POST"], status_code=201)
    configs.mount(v1)
    builder.mount(v1)
    auth_routes.mount(v1)
    members.mount(v1)
    api_keys.mount(v1)
    platform.mount(v1)
    tenant_settings.mount(v1)
    numbers.mount(v1)
    calllog.mount(v1)
    audit.mount(v1)
    contacts.mount(v1)
    integrations.mount(v1)
    routing.mount(v1)
    v1.add_api_route("/preview/call", preview_call, methods=["POST"])
    app.include_router(v1, prefix="/v1")
    app.include_router(v1, prefix="/api/v1", include_in_schema=False)

    @app.get("/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    return app
