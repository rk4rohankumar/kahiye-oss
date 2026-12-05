"""Eval-only bot for the mini eval: the tenant's compiled call in text modality, with one LLM arm.

Started once per scenario by mini_eval_summary.py run:
uv run python evals/mini_eval_bot.py -t eval --port 7861 --tenant demo --arm haiku --results /tmp/mini-eval \
    --scenario 01_hi_bye/main
"""

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast, get_args

from mini_eval_tools import EVAL_TOOLS
from pipecat.flows import FlowManager, NodeConfig
from pipecat.frames.frames import (
    Frame,
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.workers.runner import WorkerRunner

from kahiye.callsetup import prepare_call
from kahiye.contracts import BuiltinToolName, CallSetupInputs, CompiledCall
from kahiye.contracts.common import HAIKU, SONNET
from kahiye.contracts.compiled import LlmParams
from kahiye.core.db import create_engine, required_dsn
from kahiye.core.ids import new_id
from kahiye.core.settings import load_settings
from kahiye.engine.binder import BasicTools, entry_node
from kahiye.engine.pipeline import LiveProviders
from kahiye.engine.processors import SpokenTextGuard
from kahiye.engine.record import CallRecord
from kahiye.tenants.service import find_tenant_id

ARMS = {
    "haiku": LlmParams(model=HAIKU),
    "sonnet_disabled": LlmParams(model=SONNET, thinking="disabled", effort="low"),
    "sonnet_adaptive_low": LlmParams(model=SONNET, thinking="adaptive_low", effort="low"),
}
LOOKUP_BUDGET_MS = 5000


class TurnLog(FrameProcessor):
    def __init__(self, *, record: CallRecord, results: Path, scenario: str):
        super().__init__()
        self.record = record
        self.results = results
        self.scenario = scenario
        self.turn = 0
        self._started = 0.0
        self._ttft_ms: int | None = None
        self._calls: list[str] = []
        self._seen = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, LLMFullResponseStartFrame):
                self._started, self._ttft_ms = time.monotonic(), None
            elif isinstance(frame, LLMTextFrame) and self._ttft_ms is None:
                self._ttft_ms = round((time.monotonic() - self._started) * 1000)
            elif isinstance(frame, FunctionCallsStartedFrame):
                self._calls += [call.function_name for call in frame.function_calls]
            elif isinstance(frame, LLMFullResponseEndFrame):
                self._write()
        await self.push_frame(frame, direction)

    def _write(self) -> None:
        events = self.record.events[self._seen :]
        self._seen = len(self.record.events)
        line = {
            "scenario": self.scenario,
            "turn": self.turn,
            "ttft_ms": self._ttft_ms,
            "calls": self._calls,
            "tool_text_suppressed": sum(event.type == "tool_text_suppressed" for event in events),
        }
        self.turn, self._calls = self.turn + 1, []
        with self.results.open("a", encoding="utf-8") as out:
            out.write(json.dumps(line) + "\n")


def eval_node(compiled: CompiledCall) -> NodeConfig:
    tools = BasicTools(compiled, lambda kind, payload: None, lambda reason: None)
    return cast(NodeConfig, {**entry_node(compiled, tools), "functions": EVAL_TOOLS})


def build_bot(
    compiled: CompiledCall, llm: Any, results: Path, scenario: str, transport: Any = None
) -> tuple[PipelineWorker, FlowManager, TurnLog]:
    record = CallRecord(started=time.monotonic())
    aggregators = LLMContextAggregatorPair(LLMContext())
    tool_names = sorted(set(get_args(BuiltinToolName)) | {tool.name for tool in EVAL_TOOLS})
    guard = SpokenTextGuard(record=record, tool_names=tool_names, model=lambda: str(llm._settings.model))
    log = TurnLog(record=record, results=results, scenario=scenario)
    head, tail = ([transport.input()], [transport.output()]) if transport is not None else ([], [])
    pipeline = Pipeline([*head, aggregators.user(), llm, guard, log, *tail, aggregators.assistant()])
    worker = PipelineWorker(pipeline, enable_rtvi=transport is not None, idle_timeout_secs=None)
    return worker, FlowManager(llm=llm, context_aggregator=aggregators, worker=worker), log


async def run_worker(worker: PipelineWorker, *, handle_sigint: bool = False) -> None:
    runner = WorkerRunner(handle_sigint=handle_sigint)
    await runner.add_workers(worker)
    await runner.run()


async def tenant_call(slug: str) -> CompiledCall:
    settings = load_settings()
    engine = create_engine(required_dsn(settings, "database_url"))
    try:
        if (tenant_id := await find_tenant_id(engine, slug)) is None:
            raise SystemExit(f"no tenant with slug {slug}")
        inputs = CallSetupInputs(
            tenant_id=tenant_id,
            direction="web",
            call_id=new_id(),
            is_test=True,
            now=datetime.now(UTC),
            lookup_budget_ms=LOOKUP_BUDGET_MS,
            retries=0,
        )
        return (await prepare_call(engine, inputs, env=settings.env, dry_run=True)).compiled
    finally:
        await engine.dispose()


async def bot(runner_args: RunnerArguments) -> None:
    from pipecat.evals.transport import EvalTransportParams

    args = runner_args.cli_args
    assert args is not None
    compiled = await tenant_call(args.tenant)
    llm = LiveProviders(load_settings())._llm(ARMS[args.arm])
    transport = await create_transport(runner_args, {"eval": lambda: EvalTransportParams()})
    worker, flow, _ = build_bot(compiled, llm, args.results / f"{args.arm}.jsonl", args.scenario, transport)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_, client: Any) -> None:
        await flow.initialize(eval_node(compiled))

    await run_worker(worker, handle_sigint=runner_args.handle_sigint)


if __name__ == "__main__":
    from pipecat.runner.run import main

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--arm", choices=sorted(ARMS), required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--scenario", required=True)
    main(parser)
