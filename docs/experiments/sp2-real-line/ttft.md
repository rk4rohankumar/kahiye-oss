# TTFT table (sub-project 2)

Time to the first text token, N=30 per cell, nearest-rank p50 / p95, from `server/evals/ttft_table.py`
(`ttft.csv` holds the raw rows). Measured from the developer's Mac in India, not from ap-south-1; sub-project 4's
first deploy re-runs every cell from ap-south-1 and appends its rows (spec §15 2).

- Date: 2026-10-08
- Host label: `developer Mac, India, home broadband (32 Mbps down, 9 Mbps up)`
- Network preflight: `networkQuality -s` uplink 9.3 Mbps, downlink 32.0 Mbps; ping `0.0% packet loss`, rtt avg
  42.5 ms, max 141 ms
- Bedrock ap-south-1 inference profiles: not measured. The platform uses an Anthropic API key directly and has no
  Bedrock access yet (owner, 2026-10-08); the lever is re-measured from ap-south-1 at the first deploy.

| provider | model | thinking | n | p50 ms | p95 ms | errors |
|---|---|---|---|---|---|---|
| anthropic | claude-haiku-4-5 | none | 30 | 747 | 834 | 0 |
| anthropic | claude-sonnet-5 | disabled | 30 | 1058 | 1781 | 0 |
| anthropic | claude-sonnet-5 | adaptive_low | 30 | 988 | 1155 | 0 |
| bedrock | claude-haiku-4-5 | - | 0 | - | - | not measured (no Bedrock access) |
| bedrock | claude-sonnet-5 | - | 0 | - | - | not measured (no Bedrock access) |
