# Golden Plivo captures (sub-project 1a)

Scrubbed and trimmed with `spike1a.ctl scrub --max-media-per-call 100`: numbers are fake
(`+919000000001` = kahiye-dev-1, `+919000000002` = developer's mobile, `+919000000003` = second phone),
account ids are `MAXXXX…`, the numeric `accountId` in the WebSocket start message is zeros, the
`ComplianceApplicationId` is `4eXXXX…`, signature headers are `REDACTED`, local paths are relative to the
spike, and every media payload is μ-law silence (`0xFF`) of the original length. Timing (`t`) and message
order are real. `verify-golden` passed with the owner's name, every real number without `+91`, and the
numeric account id forbidden.

`latency-report.json` covers the eight 16 kHz calls that ran the adopted turn-taking (Sarvam `stream_type=fast`,
`silence_duration_ms=500`, min-words start, Sarvam-driven stop): 9c269627, 96a5c9a2, ea992358, bb112171,
fec7b2f5, c3075efb, 45144b27 and 3af4c053. Its `turn_ms` only counts turns where local Silero detected the
caller's speech, so it undercounts short replies (ADR 0001, "Baseline latency").

| CallUUID | Experiment | Direction | What it shows |
|---|---|---|---|
| 3dca5269-a264-4a62-88d3-e8be1791c21b | Task 8 call 1 | inbound | Profile B with local Silero endpointing: greeting, then silence (Silero never fired on PSTN audio) |
| f94be8ff-5f64-42ec-8e1b-b0348863dfdf | Task 8 call 2 | inbound | Sarvam server VAD; the LLM returned 400 (no credit), so dead air after the greeting |
| b300aa01-3cc1-4bd1-bb1a-d3ebb66f84ed | Task 8 call 3 | inbound | First full conversation, 6 caller turns, before turn tuning; 2 real barge-ins |
| 9c269627-548c-4a6f-a000-4070bae98c0d | Task 8 call 4 | inbound | Adopted turn-taking: 9 answered caller turns (7 timed), 4 barge-ins, 2 ignored "हाँ" backchannels |
| 23a4c4f7-8976-445f-87fb-9e01eb971b81 | E1, 5 s answer delay | inbound | Caller cancelled while ringing, 0.09 s after the 5 s-delayed answer XML went out (`CallStatus=cancel`) |
| 3f8e0084-efe7-4b66-9c48-1b0d849b6558 | E1, 10 s answer delay | inbound | Connects after a 10 s answer |
| ea25574f-87de-4b70-9502-8f7ea791bdf4 | E1, 16 s answer delay | inbound | Network releases the unanswered call at 14.7 s; the hangup arrives before the answer XML |
| 04d6bbe2-cae5-4822-b305-c0543221f0c3 | E1, 25 s answer delay | inbound | Same, released at 14.1 s |
| 8d169ef3-9000-4ca0-81ec-1522bd1413bf | E2a, answer returns 503 | inbound | `fallback_answer_url` fetched with GET (query params, valid signature); `HangupSource=Answer XML` |
| 96a5c9a2-ff9c-4345-ab4f-96b98fa3059e | E3a, our close at 15 s | inbound | Redirect POST and `DroppedStream` about 0.1 s after the close (Redirect 33 ms first); `HangupSource=Answer XML` |
| 68d55992-ba39-4975-8461-672f44d0a4ad | E3b, socket never connects | inbound | Four upgrade attempts (403 from our app), `DroppedStream` at 3.2 s, then the Redirect |
| c3075efb-c709-4bb2-910e-d09b6673d92b | E3c, engine killed at 15 s | inbound | Redirect target down: hangup 7014 "Error Reaching Redirect URL", `HangupSource=Error`, no retry |
| ea992358-2cd2-44f5-a59d-003a50674548 | E5, Transfer GET during stream | inbound | Transfer 202 but deferred; the stream and bot continue; no `transfer_xml` |
| bb112171-34df-4ba2-b102-bed1afa1d2eb | E5, Transfer POST during stream | inbound | Same as above with POST |
| fec7b2f5-041e-4a83-8d06-9c5764b61167 | E5d, Transfer GET then our close | inbound | `DroppedStream`, then `transfer_xml` (GET) the same second; second phone bridged |
| 45144b27-f6b0-4928-8894-d47bd09cc0ad | E5c, Transfer GET then REST stream stop | inbound | `transfer_xml` (GET) the same second as the 204, then `StopStream`; second phone bridged |
| cad8ed36-1e7b-4513-a8c8-f98d0f3e1575 | E7, outbound | outbound | Outbound answer params (`RequestUUID`, `ALegUUID`, `ALegRequestUUID`); the developer's network dropped mid-call, so no hangup webhook |
| f6cce9e9-ad17-4284-8205-72d580d64708 | E8, 8 kHz input | inbound | `in_rate` 8000; 2 caller turns |
| faea5a34-2ab1-4d1d-ae9b-ca6e55238aa5 | Owner retry during E5 | inbound | 9 s call at 8 kHz, no experiment |
| 8fd181fa-b2aa-4af6-8516-9b52a04e837e | Caller-side drop | inbound | Released from the caller side at 3 s, just after the greeting started |
| c585dd78-387f-49a3-aab0-af9fdf8ca2a2 | Caller-side drop | inbound | Released from the caller side at 2 s |
| 3af4c053-0d12-4f5d-9be0-909b8bc571bc | Conversation | inbound | 40 s, 2 bot replies played (a third was generated after the socket closed); the caller asked for a transfer the bot can't do |

Sub-project 1c moved this directory here from `spike/1a/golden/`; the rest of `spike/1a` stays until the
deferred E6 has run. `server/tests/golden.py` loads it and the fake Plivo WebSocket fixture (spec §14.6) replays
it. `spike1a.ctl scrub` and `verify-golden` still default to the old path, so pass `--out` and `--path`.
