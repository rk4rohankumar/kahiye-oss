# ADR 0004: Turn profile pstn_v1

- Status: Accepted
- Date: 2026-10-20
- Deciders: Rohan Kumar
- Evidence: docs/experiments/sp2-real-line/results.md, review.csv, wer.md, ttft.md, mini-eval.md; the
  `kahiye turn-report` tables for 2026-10-10 to 2026-10-20

## Context
Spec §9.7-§9.8 and §15 2: sub-project 2 compares the seeded turn profiles and the §6.2 latency levers on real
lines and publishes the winner as `pstn_v1` v1, the platform default. Targets: turn latency p95 at or under
2.5 s (S3, D8); TTFA at or under 1.0 s with p95 at or under 1.8 s (S2). Baselines (p50 / p95): 1a `pstn_c`
2692 / 3508 ms; 1c acceptance 2151 / 2405 ms; 1d acceptance `01a1105c-2710-7e81-965f-92cf60b13eca`
2069 / 6007 ms; the later 1d-era call `01a110f5-9bfa-7853-bddb-98ff6a11b707` 3648 / 5100 ms. S2's TTFA target is
judged on inbound calls: an outbound call's TTFA includes the `wait_for_user` wait (`outbound_opener.wait_s`), so
outbound TTFA is reported beside its `wait_s`.

## Decision
- Winner: `sil400` (`pstn_c+override v1 9b9d825a0562` in the report: `pstn_c` plus `stt.silence_duration_ms` 400),
  exported from call `01a158c4-5380-7fb3-88b4-f58ebc820ef5` as `pstn_v1` v1 with `kahiye turn-profile export`.
  The owner chose that call for its clean p95 and natural sentence prosody (ruling 2026-10-20); the winner is the
  lowest clean turn p95 among the measured groups (c0 3422, sil400 2944, sil300 4721 on one valid call, token
  3116, eager 6005 ms) and the owner confirmed it. No lever beyond `silence_duration_ms` 400 is kept.
- **Hash:** `sha256:88d2ac7edb7ccaeb939dcfdd6729194f6742e7e6c719360251aa11ff46d585bc`
- Measured on 6 reviewed calls on the winning hash (the minimum matrix asks for 10, see Coverage): turn p50 2148
  ms and p95 2944 ms (clean, without fallback and stop-timeout turns: 2148 / 2944 ms); inbound TTFA not measured
  (every sweep call was outbound; outbound TTFA p50 2513 ms and p95 3027 ms include `wait_s` 1.5 s); false
  interruptions 2.9 and missed barge-ins 5.7 per 100 bot turns (reviewed from the automatic candidates and the
  owner's live remarks, no recording playback), against `pstn_c`'s (`720131ad6cc7`, 4 calls) 5.9 and 0. The
  missed-barge-in rate is worse than `pstn_c`'s, from two events, one each on
  `01a12519-eefd-79c1-9753-9a7021d7c185` and `01a158c4-5380-7fb3-88b4-f58ebc820ef5`; the owner accepted it with the winner.
- p50 target: 2200 ms.
- p95: above 2.5 s (2944 ms), so D8's branch applies: keep the best lever set (`silence_duration_ms` 400), go live
  on the helpline only if callers are not abandoning turns in reviewed calls (abandoned turns were not reviewed
  in this sweep: the column is 0 by omission, a pilot gate item), and revisit D3 before building custom audio code.
- Barge-in thresholds: `barge_in.min_speech_s` 0.5, `vad.start_secs` 0.4 (the `ms03`, `ms07` and `start03` rows
  were not measured); local VAD `min_volume` 0.0 (the `vol06` row was not measured).
- Profiles A and B: not measured (owner time); they stay seeded candidates and strict xfails on the hi-IN short
  replies (Ruling 7).
- Silence: caller response gap after a bot turn p50 1183 ms / p95 5623 ms, 3 of 109 gaps over 8 s;
  `idle_timeout_s` 60 (no call ended by silence); probes and the wrap-up line stay with sub-project 3.
- Outbound opener: `wait_s` 1.5 (the 0.8 and 2.5 rows were not measured; `hello?` replies and clipped notices were
  not recorded; outbound TTFA p50 2513 ms including the wait over 26 calls).
- Disclosure `clearAudio`: cleared (unset, today's behaviour); the `discl` row was not measured; the one echo
  call had 0 disclosure talk-overs.
- Sarvam stall rule: one `stalled` `stt_reconnect` in 26 calls, on a call where the caller was talking
  (`01a158ba-c369-7ce1-b9f4-1706521bd70d`), so Sarvam may not answer its mid-stream ping; a finding for
  sub-project 9a.

### Lever decisions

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

### Coverage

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

### Echo case

| handset | calls | false interruptions (reviewed) | false-interruption candidates | echo transcripts | disclosure talk-overs |
|---|---|---|---|---|---|
| speakerphone | 1 (`01a158c6-6f44-7b73-93a2-6dfd74a2a73c`, sil400, 7 bot turns) | 0 | 0 | 0 | 0 |
| feature phone | 0 | - | - | - | gap: none borrowed; trigger "first two weeks of pilot traffic (D8 revisit)" |

Zero self-triggered opt-out, decline-recording or escalation and the `phrase_echo_suppressed` count are measured
in sub-project 3's re-run (spec §9.8, §15 3).

## Consequences
- Migration 0006 inserts `pstn_v1` v1 and makes it `platform_settings.default_turn_profile`; `pstn_c` v1 stays
  active. New tenants get `pstn_v1`; existing agents keep their explicit `pstn_c` reference until they are
  republished through sub-project 3's publish flow. The dev number runs `pstn_v1` only after
  `kahiye turn-profile set` points it there.
- The backchannel list is locale data (`locales/platform.json`), not part of the hash; a change to it is a
  code change.
- Missing matrix cells are re-run on their trigger and carried as 9a go-live gate items.
