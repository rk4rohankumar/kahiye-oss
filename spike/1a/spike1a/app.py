"""Webhook and media-socket server for the spike. Records everything, answers per the current mode."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response

from . import plivo_xml, sig
from .capture import Capture
from .config import Settings
from .state import ModeStore

RunCall = Callable[[WebSocket, dict, str, tuple[str, float] | None], Awaitable[None]]
XML = "application/xml"


async def read_params(request: Request) -> tuple[dict[str, str], str, str]:
    """Plivo posts forms; the stream-status callback may be JSON. python-multipart is not needed.

    Also returns the raw body text (the query string for GET), byte-exact, so it can be captured
    alongside the parsed params.
    """
    if request.method == "GET":
        return dict(request.query_params), "query", request.url.query
    raw = await request.body()
    raw_body = raw.decode("utf-8", "replace")
    if "json" in request.headers.get("content-type", ""):
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = {}
        return ({k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}), "json", raw_body
    return dict(parse_qsl(raw.decode("utf-8", "replace"), keep_blank_values=True)), "form", raw_body


def create_app(settings: Settings, capture: Capture, modes: ModeStore, run_call: RunCall) -> FastAPI:
    app = FastAPI()

    def callback(path: str) -> str:
        return settings.public_url + path

    async def record_hook(request: Request, kind: str) -> dict[str, str]:
        params, body_kind, raw_body = await read_params(request)
        url = sig.public_url(settings.public_url, request.url.path, request.url.query)
        signed_params = params if body_kind in ("form", "query") else None
        valid = sig.is_valid(request.method, url, dict(request.headers), settings.plivo_auth_token, signed_params)
        capture.record(
            kind,
            call_uuid=params.get("CallUUID"),
            method=request.method,
            path=request.url.path,
            query=request.url.query,
            headers=dict(request.headers),
            params=params,
            body_kind=body_kind,
            raw_body=raw_body,
            sig_valid=valid,
        )
        return params

    async def answer(request: Request) -> Response:
        params = await record_hook(request, "answer")
        call_uuid = params.get("CallUUID", "") or "unknown"
        mode = modes.get()
        if mode["answer"] == "http503":
            capture.record("answer_xml", call_uuid=call_uuid, mode=mode, status=503)
            return Response(status_code=503)
        if mode["answer"] == "delay":
            await asyncio.sleep(float(mode["delay_s"]))
        ws_path = "/ws-missing/" if mode["answer"] == "badws_redirect" else "/ws/"
        redirect = callback("/plivo/after-stream") if mode["answer"] in ("stream_redirect", "badws_redirect") else None
        body = plivo_xml.stream(
            settings.public_wss + ws_path + call_uuid, callback("/plivo/stream-status"), redirect_url=redirect
        )
        capture.record("answer_xml", call_uuid=call_uuid, mode=mode, xml=body)
        return Response(body, media_type=XML)

    @app.api_route("/plivo/answer", methods=["GET", "POST"])
    async def answer_inbound(request: Request) -> Response:
        return await answer(request)

    @app.api_route("/plivo/answer/outbound", methods=["GET", "POST"])
    async def answer_outbound(request: Request) -> Response:
        return await answer(request)

    @app.api_route("/plivo/hangup", methods=["GET", "POST"])
    async def hangup(request: Request) -> Response:
        await record_hook(request, "hangup")
        return Response(status_code=200)

    @app.api_route("/plivo/stream-status", methods=["GET", "POST"])
    async def stream_status(request: Request) -> Response:
        await record_hook(request, "stream_status")
        return Response(status_code=200)

    @app.api_route("/plivo/after-stream", methods=["GET", "POST"])
    async def after_stream(request: Request) -> Response:
        await record_hook(request, "after_stream")
        return Response(plivo_xml.speak("After stream reached. Goodbye."), media_type=XML)

    @app.api_route("/plivo/fallback", methods=["GET", "POST"])
    async def fallback(request: Request) -> Response:
        await record_hook(request, "fallback")
        return Response(plivo_xml.speak("Fallback reached. Goodbye."), media_type=XML)

    @app.api_route("/plivo/transfer.xml", methods=["GET", "POST"])
    async def transfer_xml(request: Request) -> Response:
        await record_hook(request, "transfer_xml")
        return Response(plivo_xml.dial(settings.second_phone, settings.dev_number), media_type=XML)

    @app.websocket("/ws/{call_uuid}")
    async def media(websocket: WebSocket, call_uuid: str) -> None:
        await websocket.accept()
        start_raw = await websocket.receive_text()
        capture.record(
            "ws_start",
            call_uuid=call_uuid,
            raw=start_raw,
            client=str(websocket.client),
            headers=dict(websocket.headers),
        )
        start = json.loads(start_raw).get("start", {})
        mode = modes.get()
        behaviour = (mode["ws"], float(mode["ws_after_s"])) if mode["ws"] != "normal" else None
        if mode["ws"] == "kill_after":
            # One-shot: otherwise the restarted server would kill_after the next call too.
            modes.set(ws="normal")
        await run_call(websocket, start, call_uuid, behaviour)

    return app
