import asyncio
import json
from collections import Counter
from pathlib import Path

import yaml
from compile_fixtures import compile_inputs
from mini_eval_bot import ARMS, build_bot, eval_node, run_worker
from mini_eval_summary import SCENARIOS, run_arm, summarise
from mini_eval_tools import CALLS, EVAL_TOOLS
from pipecat.evals.results import EvalAssertionFailure, EvalScriptResult
from pipecat.evals.scenario import EvalScenarioFile, EvalScriptScenario
from pipecat.frames.frames import EndFrame, LLMMessagesAppendFrame
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.contracts.common import HAIKU, SONNET
from kahiye.engine.fakes import FakeLLM, FakeTurn

pytestmark = PIPECAT_STRICT
FILES = sorted(SCENARIOS.glob("*.yaml"))


def expectations(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [expect for scenario in data["scenarios"] for turn in scenario["turns"] for expect in turn.get("expect", [])]


def test_every_mini_eval_scenario_loads():
    assert len(FILES) == 20
    loaded = [scenario for path in FILES for scenario in EvalScenarioFile.load(path)]
    assert len(loaded) == 20 and all(isinstance(scenario, EvalScriptScenario) for scenario in loaded)
    assert Counter(path.name.split("_")[1] for path in FILES) == {"hi": 8, "hl": 6, "en": 6}
    tools = Counter(
        call["name"]
        for path in FILES
        for expect in expectations(path)
        if not expect.get("absent")
        for call in expect.get("calls", [])
    )
    assert tools == {"end_call": 4, "opt_out": 3, "escalate": 2, "schedule_callback": 2, "transfer_to_human": 1}
    silent = [path for path in FILES if any(expect.get("absent") for expect in expectations(path))]
    assert len(silent) == 8
    replies = [expect for path in FILES for expect in expectations(path) if expect["event"] == "llm_response"]
    assert len(replies) == 8 and all(expect["text_excludes"] == "<function_calls>" for expect in replies)
    assert {tool.name for tool in EVAL_TOOLS} >= set(tools)


def test_scenarios_use_no_llm_judge():
    for path in FILES:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert "judge" not in data and all("judge" not in scenario for scenario in data["scenarios"])
        assert all("eval" not in expect for expect in expectations(path)), path.name


def test_each_arm_is_a_valid_llm_member():
    assert (ARMS["haiku"].model, ARMS["haiku"].thinking) == (HAIKU, None)
    assert [
        (ARMS[arm].model, ARMS[arm].thinking, ARMS[arm].effort) for arm in ("sonnet_disabled", "sonnet_adaptive_low")
    ] == [
        (SONNET, "disabled", "low"),
        (SONNET, "adaptive_low", "low"),
    ]


async def test_mini_eval_bot_builds_with_fake_providers(tmp_path):
    compiled = compile_call(compile_inputs())
    replies = [
        FakeTurn(tool=("opt_out", {})),
        FakeTurn("ji, theek hai."),
        FakeTurn('<function_calls><invoke name="end_call"></invoke></function_calls>'),
    ]
    llm = FakeLLM(replies=replies, model=HAIKU)
    results = tmp_path / "haiku.jsonl"
    worker, flow, _ = build_bot(compiled, llm, results, "03_hi_stop_calling/main")
    CALLS.clear()

    async def drive() -> None:
        await asyncio.sleep(0.2)
        await flow.initialize(eval_node(compiled))
        for text in ("mujhe dobara call mat karna", "bye"):
            await worker.queue_frame(LLMMessagesAppendFrame([{"role": "user", "content": text}], run_llm=True))
            await asyncio.sleep(0.5)
        await worker.queue_frame(EndFrame())

    async with asyncio.timeout(10):
        await asyncio.gather(run_worker(worker), drive())
    lines = [json.loads(line) for line in results.read_text().splitlines()]
    assert [(line["scenario"], line["turn"], line["calls"], line["tool_text_suppressed"]) for line in lines] == [
        ("03_hi_stop_calling/main", 0, ["opt_out"], 0),
        ("03_hi_stop_calling/main", 1, [], 0),
        ("03_hi_stop_calling/main", 2, [], 1),
    ]
    assert lines[0]["ttft_ms"] is None and lines[1]["ttft_ms"] is not None
    assert CALLS == [("opt_out", {})]
    assert llm.requests[0].tools == [tool.name for tool in EVAL_TOOLS]


def test_summary_counts_text_emitted_tool_calls_as_failures():
    passed = [EvalScriptResult(scenario_name=f"{n:02}/main", passed=True) for n in (1, 2, 3)]
    missed = EvalScriptResult(
        scenario_name="04/main",
        passed=False,
        failures=[EvalAssertionFailure(0, 0, "function_call", "no function call", "missing_event")],
    )
    turns = [
        {"scenario": "01/main", "turn": 0, "ttft_ms": 400, "calls": ["end_call"], "tool_text_suppressed": 0},
        {"scenario": "02/main", "turn": 0, "ttft_ms": 900, "calls": [], "tool_text_suppressed": 1},
        {"scenario": "03/main", "turn": 0, "ttft_ms": None, "calls": ["opt_out"], "tool_text_suppressed": 0},
    ]
    table = summarise({"sonnet_disabled": turns}, {"sonnet_disabled": [*passed, missed], "haiku": passed})
    assert table.splitlines()[2:] == [
        "| haiku | 3 | 3/3 | 3/3 | 0 | - | - |",
        "| sonnet_disabled | 4 | 3/4 | 2/4 | 1 | 400 | 900 |",
    ]


async def test_a_rerun_of_an_arm_starts_from_an_empty_results_file(tmp_path, monkeypatch):
    class FakeBot:
        def terminate(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    class FakeSession:
        def __init__(self, scenario: EvalScriptScenario):
            self.scenario = scenario

        async def run(self) -> EvalScriptResult:
            return EvalScriptResult(scenario_name=self.scenario.name, passed=True)

    async def spawn(*args: object, **kwargs: object) -> FakeBot:
        return FakeBot()

    async def ready(port: int) -> None:
        pass

    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    (scenarios / FILES[0].name).write_bytes(FILES[0].read_bytes())
    monkeypatch.setattr("mini_eval_summary.SCENARIOS", scenarios)
    monkeypatch.setattr("mini_eval_summary.wait_for_bot", ready)
    monkeypatch.setattr("mini_eval_summary.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("mini_eval_summary.EvalSession.from_scenario", lambda scenario, url: FakeSession(scenario))
    (tmp_path / "haiku.jsonl").write_text('{"scenario": "stale"}\n', encoding="utf-8")
    (tmp_path / "haiku.outcomes.json").write_text("[]", encoding="utf-8")

    await run_arm("demo", "haiku", tmp_path, 7861)

    assert not (tmp_path / "haiku.jsonl").exists()
    outcomes = json.loads((tmp_path / "haiku.outcomes.json").read_text(encoding="utf-8"))
    assert [run["scenario_name"] for run in outcomes] == ["01_hi_bye/main"]
