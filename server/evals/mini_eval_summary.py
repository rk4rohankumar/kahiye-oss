"""Run the 20 mini-eval scenarios against one LLM arm, then summarise every arm for the Sonnet thinking A/B.

Owner-run, one arm at a time, then the summary:
uv run python evals/mini_eval_summary.py run --tenant demo --arm haiku --results /tmp/mini-eval
uv run python evals/mini_eval_summary.py summary --results /tmp/mini-eval
"""

import argparse
import asyncio
import json
import math
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pipecat.evals.results import EvalAssertionFailure, EvalScriptResult
from pipecat.evals.scenario import EvalScenarioFile
from pipecat.evals.session import EvalSession

SCENARIOS = Path(__file__).parents[1] / "tests" / "fixtures" / "evals" / "mini"
BOT = Path(__file__).with_name("mini_eval_bot.py")
ARMS = ("haiku", "sonnet_disabled", "sonnet_adaptive_low")
BOT_READY_S = 60.0


def nearest_rank(values: list[int], p: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)), 1) - 1]


def summarise(results: dict[str, list[dict[str, Any]]], outcomes: dict[str, list[EvalScriptResult]]) -> str:
    lines = [
        "| arm | scenarios | task success | tool-call correct | tool calls as text | TTFT p50 ms | TTFT p95 ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for arm in [arm for arm in ARMS if arm in outcomes]:
        runs, turns = outcomes[arm], results.get(arm, [])
        as_text = {turn["scenario"] for turn in turns if turn["tool_text_suppressed"]}
        correct = [
            run
            for run in runs
            if run.scenario_name not in as_text
            and not any(failure.event_name == "function_call" for failure in run.failures)
        ]
        ttft = [turn["ttft_ms"] for turn in turns if turn["ttft_ms"] is not None]
        p50, p95 = nearest_rank(ttft, 50), nearest_rank(ttft, 95)
        lines.append(
            f"| {arm} | {len(runs)} | {sum(run.passed for run in runs)}/{len(runs)} | {len(correct)}/{len(runs)} "
            f"| {sum(turn['tool_text_suppressed'] for turn in turns)} | {p50 if p50 is not None else '-'} "
            f"| {p95 if p95 is not None else '-'} |"
        )
    return "\n".join(lines) + "\n"


def load_outcomes(path: Path) -> list[EvalScriptResult]:
    return [
        EvalScriptResult(
            scenario_name=run["scenario_name"],
            passed=run["passed"],
            failures=[EvalAssertionFailure(**failure) for failure in run["failures"]],
        )
        for run in json.loads(path.read_text(encoding="utf-8"))
    ]


def load_results(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


async def wait_for_bot(port: int) -> None:
    async with asyncio.timeout(BOT_READY_S):
        while True:
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.5)
                continue
            writer.close()
            await writer.wait_closed()
            return


async def run_arm(tenant: str, arm: str, results: Path, port: int) -> None:
    for stale in (results / f"{arm}.jsonl", results / f"{arm}.outcomes.json"):
        stale.unlink(missing_ok=True)
    outcomes: list[EvalScriptResult] = []
    for path in sorted(SCENARIOS.glob("*.yaml")):
        for scenario in EvalScenarioFile.load(path):
            bot = await asyncio.create_subprocess_exec(
                sys.executable, str(BOT), "-t", "eval", "--port", str(port), "--tenant", tenant, "--arm", arm,
                "--results", str(results), "--scenario", scenario.name,
            )  # fmt: skip
            try:
                await wait_for_bot(port)
                outcome = await EvalSession.from_scenario(scenario, f"ws://127.0.0.1:{port}").run()
            finally:
                bot.terminate()
                await bot.wait()
            assert isinstance(outcome, EvalScriptResult)
            outcomes.append(outcome)
            print(f"{arm} {scenario.name}: {'passed' if outcome.passed else 'failed'}")
    (results / f"{arm}.outcomes.json").write_text(json.dumps([asdict(run) for run in outcomes], ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--tenant", required=True)
    run.add_argument("--arm", choices=ARMS, required=True)
    run.add_argument("--results", type=Path, required=True)
    run.add_argument("--port", type=int, default=7861)
    summary = commands.add_parser("summary")
    summary.add_argument("--results", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "run":
        args.results.mkdir(parents=True, exist_ok=True)
        asyncio.run(run_arm(args.tenant, args.arm, args.results, args.port))
        return
    arms = [arm for arm in ARMS if (args.results / f"{arm}.outcomes.json").exists()]
    outcomes = {arm: load_outcomes(args.results / f"{arm}.outcomes.json") for arm in arms}
    print(summarise({arm: load_results(args.results / f"{arm}.jsonl") for arm in arms}, outcomes), end="")


if __name__ == "__main__":
    main()
