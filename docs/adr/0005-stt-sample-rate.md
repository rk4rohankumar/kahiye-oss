# ADR 0005: STT sample rate on PSTN calls

- Status: Accepted
- Date: 2026-10-20
- Deciders: Rohan Kumar
- Evidence: docs/experiments/sp2-real-line/wer.md; the `stt.sample_rate: 8000` variant's rows in results.md

## Context
Plivo streams 8 kHz μ-law. Since 1c the pipeline upsamples it to 16 kHz and declares 16000 to Sarvam (spec §9.3).
Sarvam also accepts native 8 kHz; spec §15 2 asks for the decision with WER numbers. Both arms set the pipeline
input rate and Sarvam's declared rate from one function, `in_rate(profile)` (plan 2 Ruling 31), so neither arm
can reproduce gotcha 17's empty transcripts.

## Measurements
- Replay (same caller audio, both arms, `evals/stt_replay.py`): not measured. The owner ruled on 2026-10-20 to
  finish the sweep without recording playback or reference transcripts; `wer.md` has no rows.
- Live arm (secondary): not measured. The `rate8k` variant was not run (results.md, "Lever decisions").

## Decision
16000 (unset) for `pstn_v1`, recorded as not measured: no arm was compared, so the existing 16 kHz path stays
because it is the one every call so far ran on, not because it won. A difference under 0.02 WER is treated as no
difference, and then the arm with the lower `speech_end→final` p95 wins; that comparison is deferred to the re-run.

## Consequences
- `pstn_v1`'s `stt.sample_rate` is unset (ADR 0004).
- L16 16 kHz stays closed (ADR 0007): narrowband legs carry no 16 kHz information.
- Re-run the replay in the first two weeks of pilot traffic, when Sarvam ships a new STT model, or when
  sub-project 9b's eval measures WER at 8 kHz.
