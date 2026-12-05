# Runbook: agents live (sub-project 3)

Owner-run. The live acceptance of sub-project 3 (plan 3 Task 27) follows these steps in order: two agents
published through the `config:write` API, `switch_language` mid-call, `transfer_to_human` to a second real
phone, the Hindi opt-out and escalation phrases with `drop_tool_calls` faults, the webhook sandbox receiving a
signed `call.escalated` within 10 s, a spoken don't-record request, talking over the disclosure, and the echo
case. Commands run from the repository root on the Mac that runs the dev stack (`make up`, `make dev`,
`make tunnel`), unless a step says `cd server`. Shell variables used below:

```bash
export DEV_DID='<kahiye-dev-1 in E.164>'          # the dev number
export CALLER='<your first phone in E.164>'       # the phone the drills ring (outbound smoke calls)
export HUMAN='<your second phone in E.164>'       # the phone transfer_to_human rings (front desk)
export URGENT='<the phone escalations ring, E.164>' # may be the same second phone
export SINK_HOST='<the sink tunnel host>'         # section 3
export ECHO_PHONE='<speakerphone or feature phone in E.164>' # section 5
```

Results go into `docs/experiments/sp3-agents/results.md` (call ids, event names and counts only; never a phone
number, a transcript, a signing secret or a recording). Scratch files go under `$TMPDIR`.

## 1. Budget and network preflight

Cost (real APIs): about 30 calls of about 2 minutes on Plivo, Sarvam STT, Bulbul and Haiku 4.5 at the spec's
variable cost of about $0.032 a minute (§4.6.8), so about $2, plus about 10 minutes of Plivo outbound for the second
leg of each transfer and escalation (to `$HUMAN` and `$URGENT`), plus one Bulbul prerender of 2 agents x 2 locales x
2 human-offer states. Check each provider's price page on the day and record a session ceiling (for example $5) in
the session log of `results.md` before placing calls.

Run before every session and again after any change of network, room or SIM:

```bash
networkQuality -s
ping -c 100 -i 0.2 8.8.8.8 | tail -2
```

The preflight is an early warning, not the pass/fail gate. Do not start a session on sustained loss above 1% or a
downlink under 5 Mbps; change network instead. Record the uplink, downlink and loss in the session log of
`results.md`.

The gate is per call: a call is valid only when `latency.media_in_per_s_p5 >= 45` and it has no `media_rate_low`
event. Check every call with the query in section 4 before recording it; an invalid call is re-placed after a new
preflight, never counted.

## 2. Reset, migrate, seed and publish

Start only when the plan 2 ledger (`.superpowers/sdd/2026-10-06-sp2-real-line/progress.md`) records its sweep and
the `pstn_v1` migration as closed: plan 2's sweep calls and turn reports live in this database. Stop `make dev`
(Ctrl-C) and keep a dump:

```bash
docker compose -p kahiye -f compose.dev.yml exec -T postgres pg_dump -U postgres -d kahiye -Fc > "$TMPDIR/kahiye-before-sp3.dump"
test -s "$TMPDIR/kahiye-before-sp3.dump" && ls -l "$TMPDIR/kahiye-before-sp3.dump"   # stop if this fails
```

Check, read-only, whether every stored persona and agent version still validates against plan 3's contracts:

```bash
docker compose -p kahiye -f compose.dev.yml exec -T postgres psql -U postgres -d kahiye -At -F "$(printf '\t')" -c \
  "select 'agent', id, config from app.agent_versions union all select 'persona', id, config from app.persona_versions" \
  > "$TMPDIR/sp3-configs.tsv"
cd server
uv run python - "$TMPDIR/sp3-configs.tsv" <<'EOF'
import json
import sys

from pydantic import ValidationError

from kahiye.contracts import AgentConfig, PersonaConfig

models = {"agent": AgentConfig, "persona": PersonaConfig}
failed = 0
for line in open(sys.argv[1], encoding="utf-8"):
    kind, row_id, config = line.rstrip("\n").split("\t", 2)
    try:
        models[kind].model_validate(json.loads(config))
    except ValidationError as err:
        failed += 1
        print(kind, row_id, err.error_count(), "errors")
print("failed", failed)
EOF
uv run kahiye migrate
cd ..
```

Expected: `failed 0`, then the migration to `0007`. Only when the check prints failures, reset your own dev stack
(§8.3 allows resetting development databases); otherwise skip to `seed-dev`:

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -c "drop database kahiye"
cd server
uv run kahiye bootstrap-db
uv run kahiye migrate
cd ..
```

Then, either way:

```bash
cd server
uv run kahiye seed-dev --number "$DEV_DID" --fallback-e164 "$HUMAN" --webhook-url "https://$SINK_HOST/sink"
cd ..
```

To restore the dump (only if a drill needs the old data):

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -c "drop database kahiye"
docker compose -p kahiye -f compose.dev.yml exec -T postgres pg_restore -U postgres -d postgres --create < "$TMPDIR/kahiye-before-sp3.dump"
```

`seed-dev` prints `webhook signing secret (shown once): whsec_...`; export it as `SINK_SIGNING_SECRET` in the
shell that runs the sink (section 3) and nowhere else. Create a `config:write` key, then publish the persona and
both agents through the API with your real transfer targets on the command line only:

```bash
cd server
uv run kahiye api-keys create --tenant demo --name sp3-publish --scopes config:write
export SP3_PUBLISH_KEY='<the kh_test_... token printed above>'   # this shell only, never in a file
KAHIYE_API_URL=http://127.0.0.1:8000 KAHIYE_API_KEY="$SP3_PUBLISH_KEY" uv run python ../examples/agents/publish.py \
  --transfer-e164 "$HUMAN" --urgent-e164 "$URGENT"
uv run kahiye audio prerender --tenant demo
cd ..
```

`publish.py` prints one line per item: slug, version and `config_hash`. Read the ids and record all of them in
`results.md`:

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "select slug, id, current_version_id from app.agents union all select slug, id, current_version_id from app.personas"
```

The drills ring `$CALLER` from the dev number with the agent they need (`--agent checkin` or `--agent screener`); a drill's faults
travel in that request's `_faults` variable, never in the number's column:

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin --variables '{"_faults": {"drop_tool_calls": ["opt_out"]}}'
cd ..
```

## 3. The sandbox

Run the sink in its own terminal:

```bash
cd server
export SINK_SIGNING_SECRET='whsec_...'
uv run uvicorn webhook_sink:app --app-dir ../examples/webhook-sink --host 127.0.0.1 --port 8787
```

Expose port 8787 one of two ways and record which worked in `results.md`:

- option A, a second ngrok endpoint on a free URL: `ngrok http 8787` in another terminal, then
  `kahiye seed-dev --number "$DEV_DID" --webhook-url https://<the ngrok URL>/sink`;
- option B, a path rule on the assigned domain: route `/sink` on the voice host to 127.0.0.1:8787 in the ngrok
  dashboard, then `kahiye seed-dev --number "$DEV_DID" --webhook-url "https://$SINK_HOST/sink"`.

Every session re-points the integration with `seed-dev --webhook-url`; the sink prints one JSON line per delivery
(`event_id`, `type`, `attempt`, `received_at`, `occurred_at`, `lag_ms`, `verified`).

## 4. Drills

Capture each call's id straight after it ends (the `CALL_ID` rule: the newest row, checked against the time you
rang):

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "select id, requested_at, ended_reason, latency->>'media_in_per_s_p5' as media_p5 from app.calls order by requested_at desc limit 3"
export CALL_ID='<the id>'
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "select seq, type, payload from app.call_events where call_id = '$CALL_ID' order by seq"
```

Record `ended_reason`, `media_p5` and the event names (never payload text) for every drill.

### 4.1 Two agents through the API

Place a `checkin` call: answer two questions, then say goodbye. Place a `screener` call and walk its three steps; try to finish before giving your years of experience and expect the agent to ask for them (a
`go_next` refused with `missing`). Record `node_enter` order and `answers_saved` keys.

### 4.2 switch_language

On a `checkin` call, start in Hindi, then say `English please`. Expect `language_switch {from: hi-IN, to: en-IN}`, an
English reply and an English farewell.

### 4.3 transfer_to_human

On a `checkin` call, ask for a person. Expect the transfer line, the call bridged to `$HUMAN` within about 5 s after the
line, `transfer {outcome: connected}`, `ended_reason = transfer` and no REST hangup in the engine log. Answer on
the second phone and speak both ways for 10 s. Record whether a `stream_stop` event appears (the 2 s fallback).

### 4.4 Opt-out phrase with the tool dropped

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin --variables '{"_faults": {"drop_tool_calls": ["opt_out"]}}'
cd ..
```

Answer, let the bot start a long answer, then say `मुझे कॉल मत करो` while it talks. Expect `phrase_detected
{set: opt_out}`, `fault_injected {name: opt_out}` if the model tried the tool, the confirmation line,
`ended_reason = opt_out` and one `dnc_entries` row with `source = in_call_phrase`:

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "select source, call_id from app.dnc_entries order by created_at desc limit 1"
```

Delete that row afterwards so later drills from the same phone are not refused (expected `DELETE 1`):

```bash
docker compose -p kahiye -f compose.dev.yml exec postgres psql -U postgres -d kahiye -c \
  "delete from app.dnc_entries where call_id = '$CALL_ID' and source = 'in_call_phrase'"
```

### 4.5 Escalation phrase and the sandbox

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin --variables '{"_faults": {"drop_tool_calls": ["escalate"]}}'
cd ..
```

Answer and say `एम्बुलेंस बुलाओ`. Expect the handoff line, the call bridged to `$URGENT`, an `escalation_paged`
error line in the engine log, `ended_reason = escalated`, and in the sink terminal one `call.escalated` line with
`verified: true` and a `lag_ms` under 10000, printed before the call ends. Record `event_id`, `lag_ms` and the
time the call ended.

### 4.6 A spoken don't-record request

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin --variables '{"_faults": {"drop_tool_calls": ["decline_recording"]}}'
cd ..
```

Answer and say `रिकॉर्डिंग मत करो`. Expect the recording-stopped line, the call continuing, `recording_declined
{source: phrase}`, `recording_status = declined`, no `recording_key`, and no object under the tenant's prefix in
the recordings bucket.

### 4.7 Talking over the disclosure

Ring the dev number from `$CALLER` (inbound, the tenant's default agent) and start talking as soon as the
disclosure starts. Expect the whole disclosure heard, your words in
`call_turns` as a user turn that starts before the disclosure ends, and the greeting answering them.

### 4.8 The pre-disclosure hello (outbound)

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$CALLER" --agent checkin
cd ..
```

Answer and say `hello?` before the disclosure. Expect the disclosure and greeting with no separate reply to the
hello, an `opener_gate_dropped` event, and the next answer to your first real question.

## 5. Echo case

At least 5 calls on speakerphone and at least 5 on a feature phone (or a gap row naming why none could be
borrowed), recording on, transfer targets in hours so the human offer is spoken, the caller silent throughout: let
the bot speak its disclosure, greeting and a long answer. `checkin` has escalation enabled and recording on through
the tenant default, so every detector can self-trigger. Set `ECHO_PHONE` to the handset in use and ring it 5 times
per handset:

```bash
cd server
uv run kahiye smoke-call --tenant demo --to "$ECHO_PHONE" --agent checkin
cd ..
```

Run the section 4 queries for each call; count it only when `media_p5 >= 45` and there is no `media_rate_low`
event. Expect zero `opt_out`, `recording_declined` and `escalation` events and no `escalation_paged` line; count
`phrase_echo_suppressed` events per call.

## 6. Faults hygiene

Drill faults travel per request (`_faults`), so the number's column stays empty; check it before the session and
after any drill that used it, and clear it before any other call:

```bash
cd server
uv run kahiye faults set --number "$DEV_DID" --clear
cd ..
```

Calls with faults are excluded from every aggregate.

## 7. Report

Fill one row per done-when item in `docs/experiments/sp3-agents/results.md`: call ids, the per-call gate,
`ended_reason`, the event names seen and counts. Restore nothing from `$TMPDIR/kahiye-before-sp3.dump` unless a
drill needs the old data (section 2 has the restore command); trash the dump when the session is closed.
