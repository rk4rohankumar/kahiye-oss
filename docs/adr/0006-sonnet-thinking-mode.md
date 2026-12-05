# ADR 0006: Sonnet id, thinking mode and the Bedrock lever

- Status: Accepted
- Date: 2026-10-08
- Deciders: Rohan Kumar
- Evidence: docs/experiments/sp2-real-line/ttft.csv, ttft.md, mini-eval.md

## Context
Spec §8.8, §8.13 and D3: Sonnet is the live fallback (and Haiku 4.5's successor), its thinking mode is a compiled
setting (`platform_settings.sonnet5_live_thinking`, `disabled` or `adaptive_low`) decided by the sub-project 2
mini eval, and the Anthropic-direct versus Bedrock ap-south-1 TTFT bake-off decides the Bedrock lever (§6.2
lever 5). Plan 2 keeps the spec's `claude-sonnet-5` (Ruling 21): `anthropic` 1.8.0 lists it, and Sonnet 5.5
(`claude-sonnet-5-5`) is refused by the contracts until its own TTFT cells and mini-eval arms are measured.

## Measurements
- Model availability: `client.models.retrieve` returned `claude-haiku-4-5` and `claude-sonnet-5` on the
  platform account (`ttft_table.py` stops before measuring when it does not).
- TTFT (ttft.md, `developer Mac, India, home broadband (32 Mbps down, 9 Mbps up)`, N=30 per cell, p50 / p95 ms,
  errors): Haiku 4.5 747 / 834, 0; Sonnet 5 `disabled` 1058 / 1781, 0; Sonnet 5 `adaptive_low` 988 / 1155, 0.
- Bedrock ap-south-1: not measured. The platform holds an Anthropic API key and no Bedrock access (owner,
  2026-10-08).
- Mini eval (mini-eval.md, 20 scenarios per arm): Haiku 19/20 task success and tool-call correctness, TTFT
  805 / 958; Sonnet 5 `disabled` 20/20, 20/20, 1375 / 3204; Sonnet 5 `adaptive_low` 20/20, 20/20, 1181 / 1999.
  No arm wrote a tool call as text.

## Decision
- Live Sonnet id: `claude-sonnet-5`.
- `sonnet5_live_thinking`: `adaptive_low`, by the owner's choice ("thinking low", 2026-10-08). D3's rule keeps
  `disabled` unless `adaptive_low` gains tool-call correctness; both arms scored 20/20 with no text-emitted tool
  call, so the rule alone would keep `disabled`. The owner chose `adaptive_low` on latency: it was faster at p50
  and p95 in both measurements (TTFT table 988 / 1155 against 1058 / 1781 ms; mini eval 1181 / 1999 against
  1375 / 3204 ms), and the fallback runs exactly when a turn is already late. The spec's D3 row now records
  `adaptive_low` with this reason.
- Bedrock lever: dropped for sub-project 2 (no Bedrock access, nothing measured). Plan 2 Ruling 34's 150 ms rule
  applies when it is measured; sub-project 9b revisits Bedrock as the third-tier fallback member.

## Consequences
- `kahiye platform-settings set sonnet5_live_thinking '"adaptive_low"'` was run on 2026-10-08; every call's
  snapshot records the value it compiled.
- The table was measured from the developer's Mac in India, labelled so; sub-project 4's first deploy re-runs
  `evals/ttft_table.py` from ap-south-1 (including Bedrock if access exists then) and appends rows with that host
  label.
- The 9b full eval re-checks the thinking mode before any agent runs on Sonnet as its primary.
- Moving to Sonnet 5.5 is its own decision: re-run the Sonnet TTFT cells and the two Sonnet mini-eval arms with
  `claude-sonnet-5-5`, then follow plan 2 Task 19's id procedure.
