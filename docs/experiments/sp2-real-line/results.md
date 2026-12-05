# Sub-project 2: real-line results

Filled in by the owner during Tasks 20 and 21, following `docs/runbooks/real-line-calls.md`. Call ids and counts
only: no phone number, transcript or recording. Targets: turn latency p95 ≤ 2.5 s (S3, D8); TTFA ≤ 1.0 s, p95 ≤
1.8 s (S2). Baselines: 1a `pstn_c` 2692 / 3508 ms; 1c acceptance 2151 / 2405 ms; 1d acceptance
`01a1105c-2710-7e81-965f-92cf60b13eca` 2069 / 6007 ms (p50 / p95). S2's TTFA target applies to inbound calls:
an outbound call's TTFA includes the `wait_for_user` wait (`outbound_opener.wait_s`), so outbound TTFA is reported
beside its `wait_s` and labelled "includes wait_s". The later 1d-era call with the 5.1 s p95 (Ruling 47) is
`01a110f5-9bfa-7853-bddb-98ff6a11b707` (p50 3648 / p95 5077 ms, 2026-10-06); the five calls of that day ran p95
5077-6183 ms.

Outcome: winner `sil400` (`pstn_c` plus `stt.silence_duration_ms` 400), profile hash `9b9d825a0562`; reviewed call
on it for Task 21: `01a158c4-5380-7fb3-88b4-f58ebc820ef5`. The sweep ran on 2026-10-10 and 2026-10-20 with the owner on
the phone, outbound `smoke-call`s only; review rows come from the automatic candidates and the owner's live remarks
(owner ruling 2026-10-20: no recording playback, carrier and handset `unknown`); WER was not measured (see `wer.md`).

## Session log

| date | network (`networkQuality -s` up / down, ping loss) | variants | calls placed | calls excluded (faults / test / low media rate) |
|---|---|---|---|---|
| 2026-10-10 | not recorded | c0 (500 ms), sil400, sil300 | 14 (1 rejected by the callee) | 0 / 0 / 4 |
| 2026-10-20 | not recorded (every call's `media_in_per_s_p5` was 49-50, no `media_rate_low`) | eager, token, sil400 (sil400 finals) | 12 (1 no answer, 1 owner hang-up with 0 caller turns) | 0 / 0 / 0 |

Valid sweep calls since 2026-10-10: 19 (26 placed, 4 low media rate, 2 not connected, 1 with 0 caller turns).
`stt_reconnect` events since 2026-10-10: 1, cause `stalled`, on `01a158ba-c369-7ce1-b9f4-1706521bd70d` (token
variant, 2 caller turns): the caller was talking, so Sarvam may not pong mid-stream; recorded as a finding for
sub-project 9a in ADR 0004. No `closed` reconnects.

Other findings: the token variant's first 4 calls hit Bulbul 400 on letterless text and the bot went silent (fixed in
`618c329`, deployed 2026-10-20 10:01 UTC); after the fix the owner heard choppy prosody on
`01a158c2-1f7d-7b61-a531-3a9216a34c4f`.

## Coverage

Minimum: 20 reviewed calls; 10 on the winning hash; 5 on each other variant kept past the early drop; 2 of 3
carriers; 1 speakerphone cell; 2 noisy-street calls; a feature phone when one can be borrowed.

| cell | calls | status (covered / gap) | reason | risk | re-run trigger |
|---|---|---|---|---|---|
| Jio, Android, quiet | 0 | gap | carrier and handset were not recorded for any call (owner ruling 2026-10-20); the 18 quiet calls are `unknown` / `unknown` | a carrier-specific codec or jitter problem is invisible | first deploy in ap-south-1 (sub-project 4) |
| Jio, Android, street | 0 | gap | no street call placed | noise-triggered false interruptions unmeasured | first two weeks of pilot traffic (D8 revisit) |
| Jio, Android, speaker | 0 | gap | the one speakerphone call has an `unknown` carrier and handset | see the speakerphone row | first two weeks of pilot traffic (D8 revisit) |
| Airtel, Android, quiet | 0 | gap | not recorded | as Jio | first deploy in ap-south-1 (sub-project 4) |
| Airtel, Android, street | 0 | gap | no street call placed | as Jio street | first two weeks of pilot traffic (D8 revisit) |
| Vi, Android, quiet | 0 | gap | not recorded | as Jio | first deploy in ap-south-1 (sub-project 4) |
| any carrier, feature phone | 0 | gap | no feature phone borrowed | a feature phone's echo and level are unmeasured | first two weeks of pilot traffic (D8 revisit) |
| unknown carrier, unknown handset, speakerphone (echo case) | 1 | covered (1 cell; Step 4's 5 calls not met) | `01a158c6-6f44-7b73-93a2-6dfd74a2a73c`: 0 self-interruptions, 0 echo transcripts, 0 disclosure talk-overs | one call is thin evidence for echo | first two weeks of pilot traffic (D8 revisit) |
| unknown carrier, unknown handset, quiet | 18 | covered (carrier and handset unknown) | 19 reviewed calls in all | see the carrier rows | |

Minimum matrix not met (owner ruling 2026-10-20): 19 reviewed calls (20 required); 6 on the winning hash (10
required); 0 known carriers (2 required); 0 street calls (2 required); a speakerphone cell covered by 1 call. Each
shortfall is a gap carried to ADR 0004 and to the 9a go-live gates, trigger "first two weeks of pilot traffic (D8
revisit)". `buf15` and lever rows 3, 6-11 (`svad`, `intfirst`, `backch`, `ms03`/`ms07`/`start03`, `rate8k`, `b`/`a`,
`vol06`, `discl`, `wait08`/`wait25`) were not measured: same trigger.

Gap rows use the trigger "first deploy in ap-south-1 (sub-project 4)" or "first two weeks of pilot traffic (D8
revisit)" and are carried as 9a go-live gate items.

## Per-profile measurements

Paste the tables from `kahiye turn-report` (runbook section 7) here, one block per session.

Sweep 2026-10-10 and 2026-10-20 (`--since 2026-10-10`, review file `review.csv`, no `--refs`; 5 groups, 4 excluded).
Group to variant: `720131ad6cc7` = `c0` (500 ms), `9b9d825a0562` = `sil400` (winner), `6e3cbe5e8ab5` = `sil300`,
`13757168de3e` = `eager` (on the sil400 base), `2c871da7eef3` = `token` with the short first sentence. The `calls`
column counts every non-excluded call, including not-connected and 0-turn ones; `reviewed` is the valid count.

| variant | profile | calls | reviewed | bot turns | turn p50 | turn p95 | clean p50 | clean p95 | stop_timeout share | stt_final p50 | stt_final p95 | llm_ttft p50 | llm_ttft p95 | tts_ttfb p50 | tts_ttfb p95 | ttfa p50 | ttfa p95 | interruptions /100 | false int. cand. /100 | missed barge-in cand. /100 | false interruptions /100 | missed barge ins /100 | truncated short replies /100 | abandoned turns /100 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| c0 | pstn_c+override v1 720131ad6cc7 | 4 | 4 | 17 | 2422 | 3422 | 2422 | 3422 | 0 | 1121 | 1898 | 795 | 1464 | 239 | 326 | 2993 | 3205 | 29.4 | 5.9 | 0 | 5.9 | 0 | 0 | 0 |
| sil400 | pstn_c+override v1 9b9d825a0562 | 6 | 6 | 35 | 2148 | 2944 | 2148 | 2944 | 0 | 931 | 1930 | 789 | 1114 | 247 | 718 | 2513 | 3027 | 22.9 | 2.9 | 5.7 | 2.9 | 5.7 | 0 | 0 |
| sil300 | pstn_c+override v1 6e3cbe5e8ab5 | 2 | 1 | 1 | 365 | 4721 | 365 | 4721 | 0 | - | - | 831 | 876 | 809 | 1209 | 2738 | 2738 | 200 | 0 | 0 | 0 | 0 | 100 | 0 |
| eager | pstn_c+override v1 13757168de3e | 3 | 3 | 18 | 2048 | 6005 | 2048 | 6005 | 0 | 796 | 1077 | 483 | 3470 | 194 | 819 | 1964 | 2206 | 16.7 | 0 | 0 | 0 | 0 | 0 | 0 |
| token | pstn_c+override v1 2c871da7eef3 | 7 | 5 | 16 | 2288 | 4468 | 2098 | 3116 | 0 | 904 | 1909 | 660 | 3500 | 422 | 1334 | 2191 | 3086 | 18.8 | 0 | 0 | 0 | 0 | 0 | 0 |

Excluded: faults 0, test 0, low media rate 4

Abandoned turns were not reviewed (no recording playback): the column is 0 by omission, not by measurement. The
`sil300` row rests on one valid call.

Reading the columns:
- `turn p50/p95` counts the TTFT filler as bot audio: a fallback turn's `latency_ms` runs from the caller's stop to
  the filler's first audio, not to the fallback reply (whose time is the `ttft_fallback` event's `waited_ms` plus
  `fallback_ttft_ms`). `clean p50/p95` leaves out fallback and `stop_timeout` turns.
- `speech_end→final` is arm-specific: under `pstn_c` (Sarvam `vad` endpointing) it counts from Sarvam's own
  speech end, which arrives after its silence window, so it is the decode part only; under `pstn_a` / `pstn_b`
  (`manual`) it counts from Silero's stop. Never compare it across those arms; compare arms on `stt_final` or
  `turn p50/p95`.
- One second below 45 media messages excludes the whole call as low media rate, even on a healthy line: a
  `media_rate_low` event with `count` 40-44 next to seconds above 50 is event-loop jitter, not a lossy network.

## Early drops

| variant (name, short hash) | calls | short replies missed by local VAD | turns ended by stop_timeout | dropped |
|---|---|---|---|---|
| sil300, `6e3cbe5e8ab5` | 3 placed, 1 valid (1 low media rate, 1 rejected) | not reviewed | 0 | yes, early: clean p95 4721 ms on the one valid call (about 4.7 s), a truncated-short-reply candidate and cut-ins; owner dropped it 2026-10-20 |

## Lever decisions

| lever | profile field | variant short hash | calls | turn p50 / p95 vs base | other effect | keep / drop |
|---|---|---|---|---|---|---|
| STT 8 kHz native | `stt.sample_rate` 8000 | - | 0 | - | WER (`wer.md`) | not measured (first two weeks of pilot traffic, D8 revisit) |
| Sarvam low-latency finals | `stt.stream_type` fast (kept from 1a), `stt.silence_duration_ms` 500 / 400 / 300 | `720131ad6cc7` (500), `9b9d825a0562` (400), `6e3cbe5e8ab5` (300) | 4 / 6 / 1 | clean p95 3422 (500) / 2944 (400) / 4721 (300); p50 2422 / 2148 / 365 | stt_final p95 1898 / 1930 / - | keep 400 (`sil400`, the winner); drop 300 (early drop) |
| Sarvam VAD tuning | `stt.threshold`, `min_speech_duration_ms`, `prefix_padding_ms` | - | 0 | - |  | not measured (first two weeks of pilot traffic, D8 revisit) |
| Bulbul buffer and aggregation | `tts.min_buffer_size`, `tts.text_aggregation` | `2c871da7eef3` (token); `buf15` not run | 5 (token) | clean p50 / p95 2098 / 3116 vs sil400 2148 / 2944 | owner: speech choppy and unnatural; first 4 calls hit Bulbul 400 (fixed `618c329`) | drop token (owner, prosody); buf15 not measured (first two weeks of pilot traffic, D8 revisit) |
| Interruption before the TTS reconnect | `tts.interrupt_first` | - | 0 | - |  | not measured (first two weeks of pilot traffic, D8 revisit) |
| Short first sentence | `reply.short_first_sentence` | `2c871da7eef3` (with token only) | 5 | as token |  | not kept (only measured with token; not measured alone) |
| Eager turn | stop `eager_external` | `13757168de3e` | 3 | clean p95 6005 vs sil400 2944; p50 2048 vs 2148 | llm_ttft p95 3470 ms vs 1114 ms; speculation hit rate not measured | drop |
| Backchannel-aware start | start `min_words.ignore` | - | 0 | - | false interruptions | not measured (first two weeks of pilot traffic, D8 revisit) |
| Barge-in thresholds | `barge_in.min_speech_s` 0.3 / 0.7, `vad.start_secs` 0.3 | - | 0 | - | false interruptions, missed barge-ins | not measured (first two weeks of pilot traffic, D8 revisit) |
| Local VAD min_volume | `vad.min_volume` 0.6 (on `pstn_b`) | - | 0 | - | short replies missed by local VAD | not measured (first two weeks of pilot traffic, D8 revisit) |
| Disclosure `clearAudio` held | `barge_in.clear_during_non_interruptible` false | - | 0 | - | disclosure talk-overs | not measured (first two weeks of pilot traffic, D8 revisit) |
| Bedrock ap-south-1 | (TTFT table, `ttft.md`) | - | - | - | p95 TTFT vs direct | not measured: the owner has no AWS Bedrock access (ADR 0006) |
| TTS keep-warm on the Bulbul socket | none: Pipecat 1.12 already pings the socket every 20 s; the measured cost is the reconnect on interruption, tested as `tts.interrupt_first` | - | - | - | TTS ttfb p95 | not built: Pipecat's 20 s ping already keeps the socket warm |

## Echo case

| handset | calls | false interruptions (reviewed) | false-interruption candidates | echo transcripts | disclosure talk-overs |
|---|---|---|---|---|---|
| speakerphone | 1 (`01a158c6-6f44-7b73-93a2-6dfd74a2a73c`, sil400, 7 bot turns) | 0 | 0 | 0 | 0 |
| feature phone | 0 | - | - | - | gap: none borrowed; trigger "first two weeks of pilot traffic (D8 revisit)" |

## Silence and `wait_s`

| measure | values seen | chosen for `pstn_v1` |
|---|---|---|
| caller response gap after a bot turn (p50 / p95) | 109 gaps since 2026-10-10: p50 1183 ms, p95 5623 ms, 3 over 8 s | |
| calls ended by `idle_timeout_s` | 0 of 26 (`ended_reason`: callee_request 17, callee_hangup 4, goals_met 2, callee_rejected 1, no_answer 1, other 1; none `silence`) | `idle_timeout_s` 60 stays: the largest gaps (3 over 8 s, p95 5.6 s) are far below it and no call ended by silence |
| `outbound_opener.wait_s` 0.8 / 1.5 / 2.5: pre-disclosure `hello?` replies | only 1.5 ran (26 outbound calls); 0.8 and 2.5 not measured; `hello?` replies not recorded | `wait_s` stays 1.5; smaller values not measured (first two weeks of pilot traffic, D8 revisit) |
| greeting cut or recording notice clipped after a pre-disclosure `hello?` (per `wait_s`) | not recorded | not measured |
| outbound TTFA p50 per `wait_s` (includes the wait) | 1.5 s: 2513 ms over 26 calls (includes `wait_s`; S2's TTFA target is judged on inbound calls only) | |
