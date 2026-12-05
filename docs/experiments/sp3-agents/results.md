# Sub-project 3 live acceptance: results

Filled in by the owner during plan 3 Task 27, following `docs/runbooks/agents-live.md`. Call ids, event names and
counts only: never a phone number, a transcript, a signing secret or a recording.

## Session log

Owner ruling 2026-10-21: trimmed acceptance (about 10 calls, one per done-when item, 2 speakerphone echo calls).

| Date | Network | networkQuality uplink / downlink | ping loss | Sandbox route (A ngrok endpoint / B path rule) | Notes |
|---|---|---|---|---|---|
| 2026-10-21 | not recorded here | not recorded here | not recorded here | B variant: an ngrok traffic-policy path rule forwarding `/sink` to an internal endpoint on the voice domain | The per-call gate stood in for the preflight values: every valid row below has `media_in_per_s_p5` of 46-50. Calls with a `media_rate_low` event are excluded (01a15d43-31e6-7b60-8746-f7fb148895f3, an inbound call on the `starter` agent). |

## Published configuration

| Item | Id | Version | config_hash |
|---|---|---|---|
| persona `demo_voice` | 01a15d3c-be3a-7f60-9dfe-427b74c42f03 | v1 | sha256:97713498857ae176b3fb4ba69be5e7df7c58e5b5a5271cb2c61a45e70e3d9141 |
| agent `checkin` | 01a15d3c-be85-7461-a8f0-f6ba11d2b99b | v1 | sha256:d56c5f24dfbb2d882d1e1f0be02fdc5b56ea8fcc215fac5a51f1598188fc9bb7 |
| agent `screener` | 01a15d3c-beb8-70e1-be42-07db8eac2069 | v1 | sha256:2078e60ba2c2b52e779b83e74d6e3a1b34b46239fd0da42f57e3bb588a9212b9 |

## Defects found live

Calls placed before a fix are invalid for the row they would have served; each fix names the call that proved it.

| Commit | Defect | Calls before the fix (invalid for that row) | Call that proved the fix |
|---|---|---|---|
| 577866c | The flow agent did every step in `intro` (the model never called `go_next`), and used masculine verbs for a female persona | 01a15d3e-b629-7cb3-9140-e1c97d6f9b3f (screener: its `intro` step ran to `end_call`, no step change); 01a15d3d-7cf4-7de0-8b6b-5c3c49cafd63, 01a15d40-f59e-78e1-9396-59b034ad458e, 01a15d41-e1e0-78c1-8888-f6e7327f35d5 | 01a15ea7-e743-71c3-a2dd-604ea61d2413 (`node_enter` intro, experience, availability in order) |
| 9013b13 | The Sarvam code-mixed Hindi/English transcript of the opt-out request missed the phrase set | 01a15ea3-320d-7652-9514-1c5c8b0850f0, 01a15ea4-9d70-7942-8e08-32056e5f8201 (opt-out by tool, not by phrase), 01a15ea6-36c7-7ff0-a388-ea222fdc512c | 01a15ec0-3afc-7ed0-8509-b9f110be2033 (`phrase_detected` set `opt_out`, `opt_out` source `phrase`) |
| 92f3f77 | The model did not know today's date, answered in English without `switch_language`, and ended without saving the last step | 01a15e9f-d78f-7e31-8db5-8802d9c48152, 01a15ea1-15c7-7fa3-838e-f94a83ae3189, 01a15ea7-e743-71c3-a2dd-604ea61d2413, 01a15eab-e96f-7402-8975-591664d12c82, 01a15eac-c1b6-75b1-b354-b9bb752675b3 | 01a15ebd-2180-7c90-bb6d-ac603c324f1e (`language_switch` hi-IN to en-IN, then `answers_saved` before the transfer); the screener's last-step save has no live call after the fix (see row 1 and Gaps) |

## Done-when items

Every call row passes the per-call gate (`media_in_per_s_p5 >= 45`, no `media_rate_low`); a call that fails it is
re-placed, not recorded.

| # | Done when (spec §15 3) | Call id(s) | media_p5 | ended_reason | Events seen | Result | Notes |
|---|---|---|---|---|---|---|---|
| 1 | Two agents published through the API run on real calls (check-in; 3-step screener with exits and a field guard) | checkin 01a15e9f-d78f-7e31-8db5-8802d9c48152; screener 01a15ea7-e743-71c3-a2dd-604ea61d2413 | 47; 47 | goals_met; goals_met | `node_enter`, `answers_saved` (checkin: `feeling`; screener: `years_experience`) | Partial | Both agents ran and ended cleanly. Screener `node_enter` in step order intro, experience, availability, but only the experience step saved: the availability step ended without `answers_saved` (the 92f3f77 defect; no screener call followed the fix). No refused-`go_next` or exit event was recorded, so the field guard and exits are unproven live. Both calls precede 92f3f77. |
| 2 | `switch_language` hi-IN to en-IN changes STT and TTS | 01a15ebd-2180-7c90-bb6d-ac603c324f1e | 47 | transfer | `language_switch` {from: hi-IN, to: en-IN}, `platform_note` (kind `language_switch`), `answers_saved` | Pass | The event and the platform note fired and the call went on in en-IN through a save and a transfer. Earlier 01a15ea4-9d70-7942-8e08-32056e5f8201 (no `language_switch` event; ended by an opt-out tool call) is invalid. What the lines sounded like is the owner's to add; not read from the database. |
| 3 | `transfer_to_human` reaches a second real phone | 01a15ea1-15c7-7fa3-838e-f94a83ae3189; 01a15d40-f59e-78e1-9396-59b034ad458e; also 01a15ebd-2180-7c90-bb6d-ac603c324f1e | 47; 50; 47 | transfer; transfer; transfer | `transfer` {target: Front desk, outcome: connected, status_code: 202}; `stream_stop` {status: sent} on 01a15d40 only | Pass | Owner confirmed by voice that the second phone rang with two-way audio on 01a15d40 and 01a15ea1. 01a15d40 precedes 577866c (a one-step agent, unaffected but noted). The engine log's stream-status line (`StopStream` or `DroppedStream`) was not read. |
| 4 | Echo case: zero self-triggered `opt_out`, `decline_recording`, `escalate` (speakerphone and feature phone) | 01a15eab-e96f-7402-8975-591664d12c82; 01a15eac-c1b6-75b1-b354-b9bb752675b3 | 46; 50 | goals_met; silence | none of `opt_out`, `recording_declined`, `escalation`, `media_rate_low`; `phrase_echo_suppressed` count 0 and 0 | Partial (trimmed) | Zero self-triggers on both speakerphone calls. Both precede 9013b13 and 92f3f77. Feature-phone calls and the extra repeats were not placed (Gaps). See the observation on 01a15eab below. |
| 5 | Hindi opt-out phrase while the bot talks writes DNC with `drop_tool_calls=[opt_out]` | 01a15ec0-3afc-7ed0-8509-b9f110be2033 | 47 | opt_out | `phrase_detected` {set: opt_out}, `fault_injected` {name: opt_out, field: drop_tool_calls}, `opt_out` {source: phrase} | Pass | `dnc_entries` holds no rows now, consistent with the runbook's cleanup; the `DELETE 1` output itself was not seen. |
| 6 | Hindi escalation phrase with `drop_tool_calls=[escalate]` warm-transfers; the sandbox gets a signed `call.escalated` within 10 s, before the call ends | 01a15ec1-d81e-77b2-88b5-1aba9413b73e | 46 | escalated | `phrase_detected` {set: escalation}, `transfer` {target: Urgent line, outcome: connected}, `escalation` {source: phrase, outcome: connected}, `fault_injected` {name: escalate, field: drop_tool_calls} | Pass | sink `event_id`: evt_c81273f9aea688228aac; `lag_ms`: from the sink terminal, not read here. From `webhook_deliveries`: queue `urgent`, delivered with status 200 on attempt 1, 0.45 s after the `escalation` event and 4.0 s before the call's `ended_at`. The sink's `verified` flag and the engine log's `escalation_paged` line were not read. |
| 7 | Spoken don't-record request with `drop_tool_calls=[decline_recording]`: recording stops, line plays, no object | 01a15ec0-3afc-7ed0-8509-b9f110be2033 | 47 | opt_out | `phrase_detected` {set: decline_recording}, `recording_declined` {source: phrase} | Partial | `recording_status` is `declined` and `recording_key` is empty, and the call continued until the later opt-out. No `fault_injected` for `decline_recording` was recorded (only for `opt_out`), so the tool-drop half is unproven; the MinIO bucket was not checked. |
| 8 | Talking over the disclosure does not cut it; the words are in the transcript | 01a15ea6-36c7-7ff0-a388-ea222fdc512c | 48 | opt_out | none of interest (`node_enter`, `opt_out` source `tool`) | Pass | The disclosure `system` turn ran 332-7670 ms and is not `interrupted`; the first `user` turn starts at 2581 ms, inside it, and is recorded. The zero-length greeting `system` turn is marked `interrupted`; the next `llm` reply followed. The call precedes 9013b13 (it ended by an `opt_out` tool call). |
| 9 | Preview-equals-snapshot, `llm.context_initial`, render-scope, disclosure-slot and trailer-guard tests pass in CI | — | — | — | — | Pending | CI run: pending the Task 28 full-suite run. |

## Echo case

| Call id | Handset (speakerphone / feature phone) | media_p5 | opt_out | recording_declined | escalation | escalation_paged | phrase_echo_suppressed |
|---|---|---|---|---|---|---|---|
| 01a15eab-e96f-7402-8975-591664d12c82 | speakerphone | 46 | 0 | 0 | 0 | not read | 0 |
| 01a15eac-c1b6-75b1-b354-b9bb752675b3 | speakerphone | 50 | 0 | 0 | 0 | not read | 0 |

## Opener

| Call id | Mode | Hello before the disclosure | opener_gate_dropped | Disclosure duration (s) | Notes |
|---|---|---|---|---|---|
| 01a15ea3-320d-7652-9514-1c5c8b0850f0 | outbound `checkin`, hello before the disclosure | yes (a `user` turn at 507 ms, before the disclosure at 1468 ms) | 1 (count 1) | not measured | No separate reply to the hello: the next turn is the `llm` reply to the later caller turn. Precedes 9013b13 and 92f3f77. |
| 01a15ea6-36c7-7ff0-a388-ea222fdc512c | inbound, talk-over | no | 0 | not measured | See row 8. |

## Gaps

Re-run trigger for every row marked trimmed: first two weeks of pilot traffic.

| Item | Reason | Risk | Re-run trigger |
|---|---|---|---|
| Ruling 70: an escalation that preempts a farewell whose Flows `EndFrame` is already queued still transfers and finishes, but its handoff line is not spoken (pinned by the Sarvam preempt-farewell test) | Accepted open gap (owner ruling, 2026-10-20): the queued `EndFrame` cannot be withdrawn in Pipecat 1.12 | In that rare overlap the caller hears the farewell, then the urgent line ringing, with no "connecting you" line; the transfer, the event and the webhook are unaffected | Any drill 6 or echo-case call where the farewell and an escalation overlap |
| Feature-phone echo calls and the extra echo repeats (row 4 asks for 5 per handset) | Owner ruling 2026-10-21, trimmed acceptance: 2 speakerphone calls only | A handset with a different echo path could self-trigger a detector | first two weeks of pilot traffic |
| Prompt-cache table (Step 11) | Owner ruling 2026-10-21: not measured | The cache read share on Haiku 4.5 is unrecorded | first two weeks of pilot traffic |
| Opener-length measurement (Step 12), hi-IN and en-IN | Owner ruling 2026-10-21: not measured | The disclosure plus greeting may exceed the 3-4 s target | first two weeks of pilot traffic |
| Screener last-step save, field guard and exits after 92f3f77 | No screener call was placed after the fix; the availability step ended unsaved on 01a15ea7-e743-71c3-a2dd-604ea61d2413 | A screener could end without saving its final answers | Owner places one screener call before pilot, else first two weeks of pilot traffic |
| Row 7 tool-drop (`drop_tool_calls=[decline_recording]`) and the MinIO object check | The only valid declined-recording call (01a15ec0-3afc-7ed0-8509-b9f110be2033) had no decline-recording fault | The model's own `decline_recording` tool call is unexercised live | first two weeks of pilot traffic |
| Sink `lag_ms` and `verified`, engine-log lines (`escalation_paged`, stream status), network preflight values, audible check of row 2 | Not available in the database; held in the owner's terminals | None to the verdicts; the record is incomplete | Owner adds them from the sink and engine logs |
| Dev number's A2P declaration is still draft | Carrier registration not completed | Outbound calls from the dev number are blocked from 2026-11-17 unless recorded with `--a2p-dlt-ref` | Before 2026-11-17 |

## Open observations (not fixed)

- Call 01a15d3d-7cf4-7de0-8b6b-5c3c49cafd63: background audio before the disclosure was transcribed and drew a late reply after the greeting; no `opener_gate_dropped` event on that call.
- Echo call 01a15eab-e96f-7402-8975-591664d12c82: one user turn is recorded although the caller stayed silent; the LLM ran with no new caller turn, the watchdog filler played, and the call ended `goals_met` (events: `answers_saved`, `ttft_fallback`, `end_call`). Investigate later.
