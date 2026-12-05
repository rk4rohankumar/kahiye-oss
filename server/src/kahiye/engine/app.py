import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import JSONResponse

from kahiye.core.settings import Settings
from kahiye.engine import session
from kahiye.engine.answer import answer_webhook, busy_media
from kahiye.engine.deps import EngineDeps, open_deps
from kahiye.engine.outbound import outbound_answer
from kahiye.engine.replica import is_ready, replica_running
from kahiye.engine.socket import media_socket
from kahiye.engine.taskdump import install_task_dump
from kahiye.engine.webhooks import hangup_token_webhook, hangup_webhook, stream_status, transfer_xml
from kahiye.engine.webrtc import install_webrtc_cors, webrtc_offer, webrtc_patch


def create_app(settings: Settings, *, deps: EngineDeps | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if deps is not None:
            yield
            return
        async with open_deps(settings) as opened, replica_running(opened):
            app.state.deps = opened
            install_task_dump()
            yield

    app = FastAPI(title="kahiye engine", lifespan=lifespan)
    app.state.deps = deps
    install_webrtc_cors(app, settings)

    @app.get("/live")
    async def live() -> dict[str, str | None]:
        return {"status": "ok", "replica": settings.replica_id}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        replica = request.app.state.deps.replica
        if is_ready(replica, time.monotonic()):
            return JSONResponse({"status": "ok", "replica": settings.replica_id, "state": replica.state})
        body = {"status": "unavailable", "replica": settings.replica_id, "state": replica.state}
        return JSONResponse(body, status_code=503)

    @app.post("/plivo/answer")
    async def plivo_answer(request: Request) -> Response:
        return await answer_webhook(request.app.state.deps, request)

    @app.post("/plivo/answer/outbound/{token}")
    async def plivo_answer_outbound(request: Request, token: str) -> Response:
        return await outbound_answer(request.app.state.deps, request, token)

    @app.post("/plivo/hangup")
    async def plivo_hangup(request: Request) -> Response:
        return await hangup_webhook(request.app.state.deps, request)

    @app.post("/plivo/hangup/{token}")
    async def plivo_hangup_token(request: Request, token: str) -> Response:
        return await hangup_token_webhook(request.app.state.deps, request, token)

    @app.post("/plivo/stream-status/{token}")
    async def plivo_stream_status(request: Request, token: str) -> Response:
        return await stream_status(request.app.state.deps, request, token)

    @app.api_route("/plivo/transfer-xml/{token}", methods=["GET", "POST"])
    async def plivo_transfer_xml(request: Request, token: str) -> Response:
        return await transfer_xml(request.app.state.deps, request, token)

    if settings.carrier_media_base_url is not None:

        @app.get("/plivo/media/{token}")
        async def plivo_media_file(request: Request, token: str) -> Response:
            return await busy_media(request.app.state.deps, token)

    @app.websocket("/ws/plivo/{replica}/{token}")
    async def plivo_media(websocket: WebSocket, replica: str, token: str) -> None:
        await media_socket(websocket.app.state.deps, websocket, replica, token, run_call=session.run_call)

    @app.post("/webrtc/{replica}/offer")
    async def browser_offer(request: Request, replica: str, token: str) -> Response:
        return await webrtc_offer(request.app.state.deps, request, replica, token, run_call=session.run_call)

    @app.patch("/webrtc/{replica}/offer")
    async def browser_candidates(request: Request, replica: str, token: str) -> Response:
        return await webrtc_patch(request.app.state.deps, request, replica, token)

    return app
