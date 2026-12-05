# Mini eval: the Sonnet thinking A/B (sub-project 2)

20 scenarios (`server/tests/fixtures/evals/mini/`: 8 Hindi, 6 Hinglish, 6 English; 12 expect a tool call), text
modality, deterministic expectations only, one fresh bot per scenario (`server/evals/mini_eval_summary.py`). Task
success counts scenarios whose every expectation passed; tool-call correctness counts a tool call written as text
(`tool_text_suppressed`) as a failure.

- Date: 2026-10-08
- Host label: `developer Mac, India, home broadband (32 Mbps down, 9 Mbps up)`

| arm | scenarios | task success | tool-call correct | tool calls as text | TTFT p50 ms | TTFT p95 ms |
|---|---|---|---|---|---|---|
| haiku | 20 | 19/20 | 19/20 | 0 | 805 | 958 |
| sonnet_disabled | 20 | 20/20 | 20/20 | 0 | 1375 | 3204 |
| sonnet_adaptive_low | 20 | 20/20 | 20/20 | 0 | 1181 | 1999 |

Failed scenarios per arm: haiku: 05_hi_call_later; sonnet_disabled: none; sonnet_adaptive_low: none.
