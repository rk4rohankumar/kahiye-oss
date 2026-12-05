import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, WebSocket

from kahiye.engine.deps import EngineDeps
from kahiye.engine.socket import RunCall, media_socket

SHUTDOWN_S = 5


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[int]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    config = uvicorn.Config(
        app, ws="websockets-sansio", lifespan="on", log_level="warning", timeout_graceful_shutdown=SHUTDOWN_S
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    for _ in range(500):
        if server.started:
            break
        await asyncio.sleep(0.01)
    try:
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        await task
        listener.close()


def socket_app(deps: EngineDeps, run_call: RunCall) -> FastAPI:
    app = FastAPI()

    @app.websocket("/ws/plivo/{replica}/{token}")
    async def plivo_media(websocket: WebSocket, replica: str, token: str) -> None:
        await media_socket(deps, websocket, replica, token, run_call=run_call)

    return app
