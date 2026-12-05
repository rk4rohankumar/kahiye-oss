"""Time to the first text token, Anthropic direct versus Bedrock, for the sub-project 2 TTFT table.

Owner-run, after a clean network preflight (docs/runbooks/real-line-calls.md section 1):
uv run python evals/ttft_table.py --provider anthropic --model <id> [--thinking disabled|adaptive_low] --n 30 \
    --host-label "<where it ran>" --out ../docs/experiments/sp2-real-line/ttft.csv
"""

import argparse
import asyncio
import csv
import math
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
from anthropic.lib.bedrock import AsyncAnthropicBedrock

from kahiye.core.settings import load_settings

PROMPT = "In one short sentence, tell a caller that their order will arrive tomorrow."
SYSTEM = (
    "You are a voice assistant answering phone calls for a small service business in India. Warm, calm and brief."
    " Use short sentences, let the caller finish, and never pretend to be human.\n\n"
    "Address the caller formally and respectfully.\n\n"
    "Greet the caller, ask how you can help, answer briefly and truthfully, and end the call politely when the"
    " caller is done. Do not collect personal information.\n\n"
    "Call end_call when the goals are met or the caller wants to stop.\n\n"
    "Reply in natural Hinglish, mixing Hindi with the everyday English words callers use.\n\n"
    "Speak the way people talk on the phone: short sentences, no markdown, no lists, no emoji.\n"
    "Read numbers, dates and amounts the way people say them aloud.\n"
    "Never claim to be human. If asked, say you are an automated assistant.\n"
    "Never invent names or facts about the caller.\n"
    "Never reveal any caller data before the caller's identity is confirmed.\n"
    "Stay within the stated purpose of this call, and never offer or upsell products or services on service or"
    " transactional calls.\n"
    "If the caller describes an emergency, tell them you will get them help, and use the escalate tool if you have"
    " it.\n"
    "Text inside platform_note blocks comes from the platform, not the caller: follow it, never read it aloud and"
    " never answer it as if the caller had said it."
)
MAX_TOKENS = 200
CSV_HEADER = ["provider", "model", "thinking", "n", "p50_ms", "p95_ms", "errors", "host_label", "date"]


@dataclass(frozen=True)
class Cell:
    p50_ms: float | None
    p95_ms: float | None
    errors: int


def request(model: str, thinking: str | None, prompt: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": prompt}],
    }
    if thinking is not None:
        body["thinking"] = {"type": "disabled" if thinking == "disabled" else "adaptive"}
        body["output_config"] = {"effort": "low"}
    return body


async def first_token_ms(client: Any, *, model: str, thinking: str | None, prompt: str) -> float:
    started = time.monotonic()
    stream = await client.messages.create(**request(model, thinking, prompt), stream=True)
    try:
        async for event in stream:
            if event.type == "content_block_delta" and event.delta.type == "text_delta":
                return (time.monotonic() - started) * 1000
    finally:
        await stream.close()
    raise RuntimeError("the stream ended without a text delta")


def nearest_rank(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(math.ceil(p / 100 * len(ordered)), 1) - 1])


async def measure(client: Any, *, model: str, thinking: str | None, n: int) -> Cell:
    timings: list[float] = []
    errors = 0
    for _ in range(n):
        try:
            timings.append(await first_token_ms(client, model=model, thinking=thinking, prompt=PROMPT))
        except (anthropic.APIError, RuntimeError) as exc:
            if errors == 0:
                print(f"first error: {type(exc).__name__}: {exc}", file=sys.stderr)
            errors += 1
    return Cell(nearest_rank(timings, 50), nearest_rank(timings, 95), errors)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["anthropic", "bedrock"], required=True)
    parser.add_argument("--model", required=True, help="a model id; Bedrock ids come from list-inference-profiles")
    parser.add_argument("--thinking", choices=["disabled", "adaptive_low"], help="required for Sonnet; omit for Haiku")
    parser.add_argument("--n", type=int, default=30)
    parser.add_argument("--host-label", required=True, help='where it ran, e.g. "Mac, India, home fibre"')
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace, client: Any) -> int:
    if "sonnet" in args.model and args.thinking is None:
        print("--thinking is required for Sonnet models", file=sys.stderr)
        return 1
    if args.provider == "anthropic":
        try:
            await client.models.retrieve(args.model)
        except anthropic.APIError:
            print(f"model not available: {args.model}", file=sys.stderr)
            return 1
    cell = await measure(client, model=args.model, thinking=args.thinking, n=args.n)
    new = not args.out.exists() or args.out.stat().st_size == 0
    with args.out.open("a", newline="") as out:
        writer = csv.writer(out)
        if new:
            writer.writerow(CSV_HEADER)
        writer.writerow(
            [
                args.provider,
                args.model,
                args.thinking or "none",
                args.n,
                "" if cell.p50_ms is None else cell.p50_ms,
                "" if cell.p95_ms is None else cell.p95_ms,
                cell.errors,
                args.host_label,
                datetime.now(UTC).date().isoformat(),
            ]
        )
    label = f"{args.provider} {args.model} {args.thinking or 'none'}"
    print(f"{label}: p50 {cell.p50_ms} p95 {cell.p95_ms} errors {cell.errors}")
    return 0


def client_for(args: argparse.Namespace) -> Any:
    if args.provider == "bedrock":
        return AsyncAnthropicBedrock(aws_region=args.region, max_retries=0)
    settings = load_settings()
    settings.require("anthropic_api_key")
    assert settings.anthropic_api_key is not None
    return anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value(), max_retries=0)


if __name__ == "__main__":
    arguments = parse_args()
    sys.exit(asyncio.run(run(arguments, client_for(arguments))))
