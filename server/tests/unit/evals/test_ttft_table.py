import asyncio
import csv
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from ttft_table import CSV_HEADER, SYSTEM, Cell, first_token_ms, measure, parse_args, request, run

HAIKU, SONNET = "claude-haiku-4-5", "claude-sonnet-5"


def delta(kind: str) -> SimpleNamespace:
    return SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type=kind))


class FakeStream:
    def __init__(self, events: list[tuple[float, Any]]):
        self.events = events
        self.closed = False

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for delay, event in self.events:
            await asyncio.sleep(delay)
            yield event

    async def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self, scripts: list[Any], available: tuple[str, ...] = (HAIKU,)):
        self.scripts = list(scripts)
        self.calls: list[dict[str, Any]] = []
        self.streams: list[FakeStream] = []
        self.available = available
        self.messages = SimpleNamespace(create=self._create)
        self.models = SimpleNamespace(retrieve=self._retrieve)

    async def _create(self, **kwargs: Any) -> FakeStream:
        self.calls.append(kwargs)
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script
        self.streams.append(FakeStream(script))
        return self.streams[-1]

    async def _retrieve(self, model: str) -> SimpleNamespace:
        if model not in self.available:
            request = httpx2.Request("GET", f"https://api.example.test/v1/models/{model}")
            raise anthropic.NotFoundError("not found", response=httpx2.Response(404, request=request), body=None)
        return SimpleNamespace(id=model)


async def test_first_token_is_timed_to_the_first_text_delta():
    start = SimpleNamespace(type="message_start")
    client = FakeClient(
        [[(0.05, start), (0.1, delta("thinking_delta")), (0.1, delta("text_delta")), (0.5, delta("text_delta"))]]
    )
    ms = await first_token_ms(client, model=SONNET, thinking="adaptive_low", prompt="namaste")
    assert 230 <= ms < 400
    assert client.streams[0].closed
    assert client.calls == [
        {
            "model": SONNET,
            "max_tokens": 200,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": "namaste"}],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": "low"},
            "stream": True,
        }
    ]


def test_haiku_sends_no_thinking_or_effort_and_sonnet_always_sends_both():
    assert request(HAIKU, None, "x") == {
        "model": HAIKU,
        "max_tokens": 200,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": "x"}],
    }
    disabled = request(SONNET, "disabled", "x")
    assert (disabled["thinking"], disabled["output_config"]) == ({"type": "disabled"}, {"effort": "low"})
    assert "temperature" not in disabled


async def test_measure_reports_nearest_rank_p50_and_p95_and_counts_errors():
    text = [(0.0, delta("text_delta"))]
    request_error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.example.test/v1/messages"))
    client = FakeClient([[(0.01 * n, delta("text_delta"))] for n in (1, 2, 3)] + [request_error, text])
    cell = await measure(client, model=HAIKU, thinking=None, n=5)
    assert cell.errors == 1
    assert cell.p50_ms is not None and cell.p95_ms is not None
    assert 10 <= cell.p50_ms < 30 <= cell.p95_ms < 60
    assert await measure(FakeClient([request_error]), model=HAIKU, thinking=None, n=1) == Cell(None, None, 1)


def test_the_system_prompt_is_ascii_and_sized_like_a_compiled_role_message():
    assert SYSTEM.isascii() and 1200 <= len(SYSTEM) <= 2000


async def test_the_first_error_is_printed_once(capsys):
    request_error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.example.test/v1/messages"))
    no_text = [(0.0, SimpleNamespace(type="message_stop"))]
    cell = await measure(FakeClient([request_error, no_text, request_error]), model=HAIKU, thinking=None, n=3)
    assert cell == Cell(None, None, 3)
    assert capsys.readouterr().err == "first error: APIConnectionError: Connection error.\n"


@pytest.mark.parametrize(
    "missing",
    [["--host-label"], ["--model"]],
)
def test_host_label_is_required_and_no_model_id_has_a_default(missing, capsys):
    args = {"--provider": "anthropic", "--model": HAIKU, "--host-label": "mac, India, home fibre", "--out": "x.csv"}
    argv = [part for key, value in args.items() if key not in missing for part in (key, value)]
    with pytest.raises(SystemExit) as exit:
        parse_args(argv)
    assert exit.value.code == 2
    assert missing[0] in capsys.readouterr().err


async def test_an_unavailable_model_stops_before_measuring(tmp_path, capsys):
    out = tmp_path / "ttft.csv"
    args = parse_args(
        [
            "--provider",
            "anthropic",
            "--model",
            SONNET,
            "--thinking",
            "disabled",
            "--host-label",
            "mac",
            "--out",
            str(out),
        ]
    )
    client = FakeClient([], available=(HAIKU,))
    assert await run(args, client) == 1
    assert client.calls == [] and not out.exists()
    assert capsys.readouterr().err == f"model not available: {SONNET}\n"


async def test_sonnet_without_thinking_is_refused(tmp_path, capsys):
    out = tmp_path / "ttft.csv"
    args = parse_args(["--provider", "anthropic", "--model", SONNET, "--host-label", "mac", "--out", str(out)])
    client = FakeClient([], available=(SONNET,))
    assert await run(args, client) == 1
    assert client.calls == [] and not out.exists()
    assert capsys.readouterr().err == "--thinking is required for Sonnet models\n"


async def test_a_measured_cell_appends_one_row_under_the_header(tmp_path):
    out = tmp_path / "ttft.csv"
    args = parse_args(
        ["--provider", "anthropic", "--model", HAIKU, "--n", "2", "--host-label", "mac, India", "--out", str(out)]
    )
    client = FakeClient([[(0.01, delta("text_delta"))], [(0.02, delta("text_delta"))]])
    assert await run(args, client) == 0
    rows = list(csv.reader(out.open()))
    assert rows[0] == CSV_HEADER
    assert rows[1][:4] == ["anthropic", HAIKU, "none", "2"] and rows[1][6:8] == ["0", "mac, India"]


def test_the_committed_ttft_file_has_the_header_and_whole_rows():
    committed = Path(__file__).parents[4] / "docs/experiments/sp2-real-line/ttft.csv"
    header, *rows = list(csv.reader(committed.open(newline="")))
    assert header == CSV_HEADER
    assert all(len(row) == len(CSV_HEADER) and row[7] for row in rows)
