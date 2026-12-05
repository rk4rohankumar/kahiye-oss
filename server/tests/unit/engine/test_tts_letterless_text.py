import json

from websockets.protocol import State

from kahiye.engine.pipeline import KahiyeSarvamTTS


class Socket:
    state = State.OPEN

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))


def tts_with_socket() -> tuple[KahiyeSarvamTTS, Socket]:
    tts = KahiyeSarvamTTS(api_key="k")
    socket = Socket()
    tts._websocket = socket  # pyright: ignore[reportAttributeAccessIssue]
    return tts, socket


def texts(socket: Socket) -> list[str]:
    return [m["data"]["text"] for m in socket.sent if m["type"] == "text"]


async def test_text_without_a_letter_is_held_for_the_next_piece():
    tts, socket = tts_with_socket()
    for piece in ["ठीक", " है", "।", " ", "5", " बजे", ","]:
        await tts._send_text(piece)
    assert texts(socket) == ["ठीक", " है", "। 5 बजे"]


async def test_a_flush_drops_held_punctuation_and_the_next_answer_starts_clean():
    tts, socket = tts_with_socket()
    await tts._send_text("हाँ")
    await tts._send_text("।")
    await tts.flush_audio()
    await tts._send_text("जी")
    assert texts(socket) == ["हाँ", "जी"]
    assert [m["type"] for m in socket.sent] == ["text", "flush", "text"]
