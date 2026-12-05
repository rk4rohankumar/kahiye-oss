from starlette.types import Message, Receive, Scope, Send

from kahiye.api.contacts import UPLOAD_LIMIT, ImportSizeGuard

SCOPE: Scope = {"type": "http", "method": "POST", "path": "/v1/contacts/import", "headers": []}


async def drive(app) -> list[Message]:
    chunks = [b"x" * (UPLOAD_LIMIT // 2 + 1)] * 3
    sent: list[Message] = []

    async def receive() -> Message:
        if chunks:
            return {"type": "http.request", "body": chunks.pop(), "more_body": bool(chunks)}
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await ImportSizeGuard(app)(SCOPE, receive, send)
    return sent


async def test_no_413_after_the_app_started_its_response():
    async def early(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 400, "headers": []})
        while (await receive())["type"] == "http.request":
            pass
        await send({"type": "http.response.body", "body": b"early"})

    sent = await drive(early)
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
    assert (sent[0]["status"], sent[1]["body"]) == (400, b"early")


async def test_the_413_carries_a_request_id():
    async def reader(scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive())["type"] == "http.request":
            pass
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent = await drive(reader)
    start = sent[0]
    assert start["status"] == 413
    assert any(name == b"x-kahiye-request-id" and value.startswith(b"req_") for name, value in start["headers"])
