# Runbook: real-line calls (sub-project 2)

Owner-run. Every live session in sub-project 2 (the turn-profile sweep, the echo case, the fault drills, the
`wait_s` and silence measurements) follows these steps in order. Commands run from the repository root on the Mac
that runs the dev stack (`make up`, `make dev`, `make tunnel`), unless a step says `cd server`. Shell variables
used below:

```bash
export DEV_DID='<kahiye-dev-1 in E.164>'      # the dev number callers ring
export CALLEE='<your second phone in E.164>'  # the phone outbound calls ring
export SINCE='<first sweep date, YYYY-MM-DD>' # the FIRST session's date; copy the same value into every later session
```

`SINCE` is the start of the whole experiment dataset, not today: set it once on the first sweep day (`date -u +%F`
then), write it into `results.md`'s session log, and paste that same value in every later session. A fresh
`date -u +%F` on day 2 would silently drop day 1's calls from the report.

Results go into `docs/experiments/sp2-real-line/results.md` and `docs/experiments/sp2-real-line/review.csv`
(call ids and counts only; never a phone number, a transcript or a recording). Scratch files (variant profiles,
recordings, the report) go under `$TMPDIR`, and every recording is trashed after listening.

Cost (real APIs, plan 2 Tasks 19-20): about 110 calls of about 3 minutes (the drills, the sweep and the echo case),
at the spec's variable cost of about $0.032 a minute for Plivo, Sarvam STT and Bulbul with Haiku 4.5 (§4.6.8:
Plivo ₹0.38/min, Sarvam STT ₹30/hour, Bulbul ₹3 per 1k characters), plus about $0.006-0.009 a minute on calls and
turns answered by Sonnet; the WER replay streams the caller channel of at least 10 calls to Sarvam STT twice (about
60 minutes at ₹30/hour); the TTFT table sends 30 requests per cell, 3 Anthropic cells and up to 3 Bedrock cells
(about 400 input and at most 200 output tokens each); the mini eval runs 20 scenarios in each of 3 arms (two on
Sonnet 5) with the tenant's compiled prompt. Check each provider's price page on the day, and confirm the
session's budget before placing calls.

## 1. Network preflight

Run before every session and again after any change of network, room or SIM:

```bash
networkQuality -s
ping -c 100 -i 0.2 8.8.8.8 | tail -2
```

The preflight is an early warning, not the pass/fail gate: ICMP to 8.8.8.8 is not the phone → carrier → Plivo →
WSS → Mac path. `0.0% packet loss` is the normal reading; do not start a session when it shows obvious impairment
(sustained loss above 1%, or a downlink under 5 Mbps), and change network instead. Record the `networkQuality -s`
uplink and downlink and the ping loss in the session log of `results.md`.

The gate is per call: a call is analytically invalid when its `latency.media_in_per_s_p5` is below 45 or it has a
`media_rate_low` event, whatever the preflight said. `kahiye turn-report` excludes such calls and counts them under
"low media rate"; if a session produces any, stop, change network and re-run the preflight before the next call.

Why: on 2026-10-06 the Mac's connection had 10-15% packet loss and 1.8 Mbps downlink. Plivo's media stream then
arrived as near-silence at about 19 messages a second instead of 50, and the bot heard nothing; no error was
logged. Every call now records `media_in_per_s_p5` in `calls.latency` and writes a `media_rate_low` event when a
second carries fewer than 45 messages; the report excludes those calls, so a lossy session costs calls rather than
corrupting the comparison.

## 2. Choose the variant

Every variant is a complete turn profile. Build it from a seeded profile with `jq`, then validate it by setting
it on the dev number (inbound) or keep the file for the request (outbound):

```bash
P=server/src/kahiye/profiles
V="$TMPDIR/variant.json"
jq '.stt.sample_rate = 8000' $P/pstn_c.json > "$V"                       # STT 8 kHz native arm
jq '.stt.silence_duration_ms = 400' $P/pstn_c.json > "$V"                # Sarvam low-latency finals (also 300)
jq '.tts = {"min_buffer_size": 20, "text_aggregation": "token"}' $P/pstn_c.json > "$V"
jq '.tts = {"interrupt_first": true}' $P/pstn_c.json > "$V"
jq '.reply = {"short_first_sentence": true}' $P/pstn_c.json > "$V"
jq '.user_turn_strategies.stop = [{"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 2.0}]' $P/pstn_c.json > "$V"
jq '.user_turn_strategies.start[0].ignore = "backchannels"' $P/pstn_c.json > "$V"
jq '.barge_in.min_speech_s = 0.3' $P/pstn_c.json > "$V"                  # barge-in threshold (also 0.7)
jq '.vad.start_secs = 0.3' $P/pstn_c.json > "$V"                         # barge-in threshold: VAD start
jq '.vad.min_volume = 0.6' $P/pstn_b.json > "$V"                         # local VAD min_volume on profile B
jq '.barge_in.clear_during_non_interruptible = false' $P/pstn_c.json > "$V"
jq '.stt += {"threshold": 0.5, "min_speech_duration_ms": 200, "prefix_padding_ms": 200}' $P/pstn_c.json > "$V"
jq '.outbound_opener.wait_s = 0.8' $P/pstn_c.json > "$V"                  # also 2.5
cp $P/pstn_a.json "$V"                                                   # profile A
cp $P/pstn_b.json "$V"                                                   # profile B
```

Combine levers by chaining `jq` filters. The engine names an override `<base>+override` and groups it by the hash
of its own config, so every distinct file is its own group in the report.

Inbound variant (the number keeps it until cleared):

```bash
cd server
uv run kahiye turn-profile set --number "$DEV_DID" "$(cat "$TMPDIR/variant.json")"
uv run kahiye turn-profile set --number "$DEV_DID" --clear    # back to the agent's profile
cd ..
```

Outbound variant (per request; the dev number's column is never read for outbound calls):

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLEE" --variables "$(jq -c '{_turn_profile_override: .}' "$TMPDIR/variant.json")"
cd ..
```

Early drop: after 3 calls on a variant, drop it when local VAD missed more than 1 in 5 short replies or
`stop_timeout` ended more than 1 in 5 turns (the report's `stop_timeout share` column). Those calls still count
toward the 20-call minimum.

## 3. Place the calls

Minimum matrix (record each missing cell in the coverage table of `results.md` with its reason, risk and
re-run trigger):

- at least 20 reviewed calls overall, at least 10 on the winning hash and at least 5 on every other variant kept
  past the early drop;
- at least 2 of the 3 carriers (Jio, Airtel, Vi);
- at least 1 speakerphone cell (the echo case's 5 calls) and at least 2 calls from a noisy street;
- a feature phone when one can be borrowed.

Per call: say short Hindi replies (`haan`, `ji`, `theek hai`, `haan bataiye`), interrupt the bot once with two
or more words, try one backchannel (`haan`) while it speaks, and stay silent once for at least 10 s after a bot
turn (silence and `idle_timeout_s` behaviour). For outbound calls, answer and say `hello?` before the disclosure
on some calls to measure `wait_s`. Note the call id (the last row of the review query in section 6) and the cell
straight after each call.

## 4. The echo case

At least 5 calls on speakerphone and at least 5 on a feature phone (or a gap row), recording on, the caller
silent throughout: let the bot speak its disclosure, greeting and a long answer to one question asked at the
start. Mark these rows `echo_case` `yes` in `review.csv`. The report's echo section counts false interruptions,
echo transcripts (caller text overlapping bot text spoken within 1.4 s before the final) and caller talk-over
during the disclosure. Self-triggered `opt_out`, `decline_recording` and `escalate` are measured in sub-project 3,
when those detectors exist.

## 5. Fault drills

```bash
cd server
uv run kahiye faults set --number "$DEV_DID" '{"stt_fail_after_s": 20}'
# ring the dev number, talk for 20 s: expect the cached apology, the closing and ended_reason provider_error
uv run kahiye faults set --number "$DEV_DID" '{"llm_ttft_delay_s": 5}'
# ring the dev number, ask one question: expect the filler, then the fallback model's answer
uv run kahiye faults set --number "$DEV_DID" --clear
cd ..
```

Calls with faults are excluded from every aggregate and counted under `Excluded: faults` in the report.

## 6. Review

List the session's calls (read-only, on the dev stack):

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "select id, requested_at, ended_reason, latency->>'turn_p95' as turn_p95, latency->>'media_in_per_s_p5' as media_p5 from app.calls order by requested_at desc limit 10"
```

Fetch a call's stereo recording by its `calls.recording_key` (the caller is the left channel). Save this fetcher
once as `$TMPDIR/fetch_recording.py`; it reads the dev database and MinIO through `load_settings()` in your own
process and prints only the file size:

```python
import asyncio
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from kahiye.core.db import create_engine, required_dsn, tenant_tx
from kahiye.core.models.runtime import Call
from kahiye.core.settings import load_settings
from kahiye.core.storage import Storage
from kahiye.tenants.service import find_tenant_id


async def recording_key(call_id: UUID) -> str:
    engine = create_engine(required_dsn(settings, "database_url"))
    tenant_id = await find_tenant_id(engine, "demo")
    assert tenant_id is not None
    async with tenant_tx(engine, tenant_id) as conn:
        key = await conn.scalar(select(Call.recording_key).where(Call.id == call_id))
    await engine.dispose()
    assert key is not None, f"call {call_id} has no recording_key"
    return key


settings = load_settings()
out = Path(sys.argv[2])
out.write_bytes(Storage(settings).get("recordings", asyncio.run(recording_key(UUID(sys.argv[1])))))
print(f"{out}: {out.stat().st_size} bytes")
```

Listen, then trash the file:

```bash
cd server
uv run python - <call_id> "$TMPDIR/<call_id>.wav" < "$TMPDIR/fetch_recording.py"
afplay "$TMPDIR/<call_id>.wav"
trash "$TMPDIR/<call_id>.wav"
cd ..
```

Add one row per call to `docs/experiments/sp2-real-line/review.csv`:
`call_id,cell,carrier,handset,setting,echo_case,false_interruptions,missed_barge_ins,truncated_short_replies,abandoned_turns,notes`.
`setting` is one of `quiet`, `street`, `speaker`. Counts are what you heard; `notes` holds no transcript text.

For WER, write the caller's words of a call to `~/kahiye-wer-refs/<call_id>.txt` (outside the repository), fetch
its recording into `~/kahiye-wer-refs/audio/` and replay its caller channel through both STT arms:

```bash
mkdir -p ~/kahiye-wer-refs/audio
cd server
uv run python - <call_id> ~/kahiye-wer-refs/audio/<call_id>.wav < "$TMPDIR/fetch_recording.py"
uv run python evals/stt_replay.py --wav ~/kahiye-wer-refs/audio/<call_id>.wav --ref ~/kahiye-wer-refs/<call_id>.txt --rate 8000 --rate 16000
cd ..
```

`~/kahiye-wer-refs/` stays outside the repository and is trashed once the STT sample-rate ADR is accepted.

## 7. Report

```bash
cd server
uv run kahiye turn-report --tenant demo --since "$SINCE" --review ../docs/experiments/sp2-real-line/review.csv \
  --refs ~/kahiye-wer-refs --out "$TMPDIR/turn-report.md"
cd ..
```

Paste the tables from `$TMPDIR/turn-report.md` into `results.md` under the session's date. One row per profile
group (`name vN <short hash>`); excluded calls are counted, never pooled.
