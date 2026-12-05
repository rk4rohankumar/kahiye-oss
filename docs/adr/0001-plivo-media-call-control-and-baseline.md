# ADR 0001: Plivo media, call control and baseline latency

- Status: Draft (Tasks 8-9 observed; E6 deferred until the bot is complete, owner's decision 2026-09-27)
- Date: 2026-09-27
- Deciders: Rohan Kumar
- Evidence: server/tests/fixtures/plivo/golden/ (scrubbed captures, per-call README; moved from spike/1a/golden/
  in sub-project 1c), server/tests/fixtures/plivo/golden/latency-report.json

## Context
Sub-project 1a (spec §15) had to settle the carrier behaviours that 1b-1d and the go-live design depend on
before any product code is written. Every observation below comes from one developer handset on one mobile
operator, calling kahiye-dev-1 through an ngrok tunnel on a Mac. Treat single-call results as observations,
not guarantees.

## Anchoring
- Media through `ngrok http 8101 --url https://your-assigned-name.ngrok-free.dev` (no --region; deprecated):
  accepted. Every call with a hangup webhook ended with HangupCauseCode 4000, except the deliberate E3c kill
  (c3075efb, 7014). E7 (cad8ed36) lost its hangup webhook to the Mac's network outage, so its cause is unknown.
  None saw 4590 or 2070. The answer webhook reports `RouteType=Domestic_Anchored` and `ComplianceStatus=accepted`.
- ngrok session leg region and agent-edge latency (/api/status): `in`, 25 ms.
- Dev domain resolves to: 13.204.133.7, 3.6.115.182, 3.6.98.232, 35.154.102.28, 3.6.115.64 (AWS ap-south-1 ranges).
  Plivo's WebSocket client address / x-forwarded-for: 3.7.4.233 and 3.7.220.174 (varies per call).

## Webhooks and signatures
- Inbound answer params seen: BillRate, CallStatus, CallUUID, CallerName, ComplianceApplicationId, ComplianceStatus,
  CountryCode, Direction, Event, From, ParentAuthID, RouteType, STIRAttestation, STIRVerification, SessionStart, To.
  `From`/`To` arrive without the leading `+` (`919000000002`); `CallerName` carries it (`+919000000002`).
  Outbound answer params (E7): the inbound set minus CallerName, plus RequestUUID, ALegUUID and ALegRequestUUID,
  all equal to CallUUID; `Direction=outbound`, `CallStatus=in-progress`. The outbound `start.callId` also equals CallUUID.
- Signature V3 validates against the public URL: yes, on every HTTP webhook seen: answer, hangup, stream-status,
  after-stream, fallback and transfer XML. That includes GET webhooks (fallback, transfer XML), whose params arrive
  in the query string. Against the local URL: no (by construction).
- Webhook signature headers: X-Plivo-Signature, -V2, -V2-Nonce, -Ma-V2, -V3, -V3-Nonce, -Ma-V3, plus X-Plivo-Cloud.
- Stream-status callback body format: form-encoded POST; signature validates: yes. Events seen: `StartStream`,
  `ClearedAudio` after every clearAudio we sent, `DroppedStream` when our side closed the socket or it never
  connected, and `StopStream` when the stream was stopped through the REST API. No stream event arrived when the
  caller hung up. Whether Plivo sends `DroppedStream` when the engine host dies is unknown: on E3c and E7 the server
  or tunnel was down, and no callback was captured or re-sent.
- WebSocket upgrade carries X-Plivo-Signature-V3, -V3-Nonce and -Ma-V3; Origin is `http://<dev domain>`; it offers
  `Sec-WebSocket-Protocol: audio.drachtio.org`. The spike accepted without choosing a subprotocol and Plivo streamed
  anyway. The spike never validated the upgrade's signature, so whether it verifies, and over which URL, is open.
- `start.callId` equals `CallUUID`: yes. The start message is `{event: "start", sequenceNumber: 0, start: {...},
  extra_headers: "{}"}`, with `start` holding callId, streamId, accountId (numeric), tracks `["inbound"]` and
  mediaFormat `{encoding: audio/x-mulaw, sampleRate: 8000}`.

## Answer timing and fallback (E1, E2)
- Effective answer_url budget: between 10 s and about 14 s, set upstream of Plivo. A 10 s answer delay connected
  (3f8e0084). With 16 s and 25 s delays (ea25574f, 04d6bbe2) the caller heard a "number unavailable" announcement
  (Kannada, then English, per the owner) and the call was released 14.7 s and 14.1 s after the answer fetch, before
  Plivo answered: `CallStatus=cancel`, `HangupCause=ORIGINATOR_CANCEL`, `HangupSource=Caller`, `Duration=0`. Plivo's
  data doesn't say which network ran the timer. Plivo's own answer_url timeout is longer than about 14 s and was
  never reached. Retries per call: none (one answer fetch each).
  Ringback while pending: none. The owner recalls no ringing tone before the announcement; the caller hears
  silence while the answer webhook is pending.
- Failure cause code for a too-slow answer: none from Plivo; the caller side released the call first (4000,
  ORIGINATOR_CANCEL).
- fallback_answer_url fetched on HTTP 503: yes (8d169ef3). It was fetched with GET, the `fallback_method` the spike
  configured, with params in the query and a valid signature; Plivo played its XML and logged
  `HangupSource=Answer XML`. On timeout: not run, since the caller side releases the call at about 14 s.

## Stream end and hand-off (E3, E4, E5)
- `<Redirect>` after `<Stream keepCallAlive>` on a normal close: runs (96a5c9a2). About 0.1 s after our close at
  15 s, Plivo POSTed the Redirect URL and sent `DroppedStream`, the Redirect 33 ms first. The caller heard its XML.
  The two arrive together in no fixed order (on 68d55992 DroppedStream came first).
- When the WebSocket never connects: the Redirect runs too (68d55992). Plivo tried the upgrade four times about 1 s
  apart (our app rejected the unknown path with 403 each time), then sent `DroppedStream` 3.2 s after answering and
  fetched the Redirect. A network-level failure (refused or timed-out TCP) wasn't tested and may time differently.
- When the engine is killed mid-call: the call ends (c3075efb). Plivo ended it with HangupCauseCode 7014 "Error
  Reaching Redirect URL", `HangupSource=Error`, in the same second as the kill. ngrok logged two refused connections
  in that second: the Redirect, and either a retry or the DroppedStream callback. Nothing reached the server once it
  was back about 1 s later, and no DroppedStream callback ever arrived. The caller heard the call drop.
- Stream-failure events: `Event=DroppedStream` with `Error="connection disconnected with the remote service"`, both
  for our close and for a rejected upgrade. A REST stop gives `Event=StopStream`. These callbacks carry CallUUID,
  Error, Event, From, ParentAuthID, ServiceURL, StreamID, Timestamp, To, status_callback_method and
  status_callback_url; there is no StatusReason field.
- REST Transfer (`POST /Call/{uuid}/`, legs=aleg) during an active keepCallAlive stream: accepted (202, "transfer
  executed") but deferred. On ea992358 (GET) and bb112171 (POST) the stream stayed up, the bot kept talking, and the
  transfer never ran before the caller hung up. It runs as soon as the stream ends:
  - our WebSocket close 4 s after the transfer (fec7b2f5): `DroppedStream`, then the transfer XML fetched the same second;
  - `DELETE /Call/{uuid}/Stream/` 2 s after the transfer (45144b27): 204, transfer XML fetched the same second, then
    `StopStream`.
  Both times Plivo fetched the aleg_url with GET (the `aleg_method` the spike passed), params in the query and a
  valid signature, dialled the second phone and bridged it. On 45144b27 the owner heard ringback while the second
  phone rang; on fec7b2f5 nobody noted what the caller heard. POST was accepted too but only ran into the deferral.
- GET to a public S3 object: not testable in 1a (no S3); check at the first deploy (sub-project 4)

## REST host and subaccounts (E6)
- API host for the India-region org: api.plivo.com works. GET /Account/ returned 200; Call create (201), Transfer
  (202), Stream DELETE (204) and Application update (202) all used it.
- Subaccounts: deferred. The owner chose on 2026-09-27 to run E6 once the bot is complete, so these stay open:
  whether subaccount credentials can hang up a call on a subaccount number, and which token signs a subaccount
  number's webhooks (X-Plivo-Signature-V3 with the subaccount token? is -Ma-V3 present?). Needed before tenants get
  their own subaccounts.

## Dialling
- `090000 00001` works (owner-confirmed); `+91 90000 00001` also reached Plivo. One early attempt got the
  operator's "number you have dialled is invalid" and never reached Plivo. The next attempt, about 80 s later,
  connected. How the failed attempt was dialled wasn't recorded, so a missing trunk prefix is the likely cause, not
  an observed one.

## Turn-taking on PSTN audio
This section records why the spike left spec §9.7's profile B. Sub-project 2 builds on it.

1. **Local Silero, as configured, couldn't drive Sarvam's endpointing on this phone audio.** Profile B used Silero
   (confidence 0.7, start 0.4 s, stop 0.2 s) to mark turns and sent Sarvam manual `speech_start`/`speech_end`. On
   the first call (3dca5269) the bot greeted and then went silent. Silero on 8 kHz μ-law audio upsampled to 16 kHz
   caught only 0.2-0.4 s of each short reply, so it never reached "speaking", and Sarvam never got a boundary.
   Replaying the captured audio with Sarvam's server VAD (`endpointing="vad"`) transcribed it correctly.
2. **Explicit turn strategies silently override Sarvam's recommended ones.** With `endpointing="vad"` the
   Pipecat adapter recommends turn strategies driven by Sarvam's `vad.speech_start`/`vad.speech_end`. Passing
   our own `user_turn_strategies` replaces them. Our SpeechTimeout stop still keyed off local Silero, so on
   call b300aa01 turns took 3.0 s at p50, and the bot stopped 1.2-2.2 s after the caller started talking over it.
3. **Replay measurements** (b300aa01's inbound audio, five configs streamed at real-time pace, same audio;
   "first partial" is the first partial with text):

   | Setting | Server speech start after onset | First partial after onset | Final after speech end |
   |---|---|---|---|
   | default, 16 kHz | 0.19-0.34 s | 0.67-0.77 s | 1.30-1.52 s |
   | default, 8 kHz native | 0.14-0.34 s | 0.58-0.76 s | 1.30-1.50 s |
   | `stream_type=fast` | 0.19-0.34 s | 0.30-0.72 s | 1.35-1.47 s |
   | `silence_duration_ms=500` | 0.19-0.44 s | 0.67-0.75 s | 0.82-1.03 s |
   | fast + 500 ms, 8 kHz | 0.15-0.34 s | 0.31-0.73 s | 0.82-1.00 s |

   Transcripts were identical across all five. 8 kHz native matched 16 kHz upsampled in text and timing.
   Partials are cumulative. Fast mode also sends an empty partial about 40-50 ms after speech start, then
   re-streams the whole utterance about every 0.5 s. On half the utterances the first word came as early as
   0.30-0.39 s; on the rest it came about as late as in default mode (0.02-0.05 s earlier).
4. **Adopted for the spike (commit e4b772f):** `stream_type=fast`, `silence_duration_ms=500`. Turns start on
   `MinWordsUserTurnStartStrategy(min_words=2)` over partials; Pipecat uses 1 word when the bot is silent.
   Turns stop on `ExternalUserTurnStopStrategy(timeout=0.2)`, meaning Sarvam's speech_end plus its final
   transcript. Silero stays in the pipeline only because the adapter times STT TTFB from it.
5. **Result on call 9c269627** (120 s; 9 caller turns got a reply, a 10th started just before hangup, 7 were timed):
   - Turn latency p50 2.76 s, down from 3.0 s. Transcription 0.64-0.75 s (was 1.20-1.32 s), turn detection
     0.2 s, LLM 0.68-1.16 s, sentence aggregation 0.24-1.05 s (0.24 s on a one-word first sentence), TTS first byte
     0.2 s.
   - Both single-word "हाँ" backchannels during bot speech were ignored, as intended.
   - Of the four barge-ins, three stopped the bot 1.0-1.1 s after the caller's onset: the start strategy fired
     0.77-0.81 s after onset, and the TTS reconnect below added the rest. The fourth took 2.6-2.8 s: "रुको" said six
     times stayed a one-word partial for 1.3 s.
   - Each interruption also spends 0.23-0.26 s inside Pipecat's `InterruptibleTTSService`, which reconnects
     the Sarvam TTS websocket before it passes the InterruptionFrame on to the output transport.
6. **Open for sub-project 2** (not changed in the spike):
   - A backchannel-aware start strategy: interrupt on the first word that isn't a per-language backchannel
     (हाँ, हम्म, अच्छा, जी, ठीक, ok). The first one-word partial arrived 0.39-1.17 s after onset on the live
     barge-ins (0.30-0.72 s in the replay), against 1.0-2.8 s today, and it fixes the repeated-"रुको" case. The
     TTS reconnect still adds about 0.25 s unless it is fixed too.
   - Push the interruption downstream before the TTS reconnect, which saves about 0.25 s. Needs a test that
     stale audio from the old context can't leak.
   - Sentence aggregation is now the largest piece after the LLM. Shorter first sentences (prompt), or
     aggregating on the first clause, cut it.
   - LLM TTFB: `cache_read_input_tokens` was 0 on every turn, but the spike's prompts (274-1872 tokens) are below
     Claude Haiku 4.5's minimum cacheable length (4096 tokens), so caching only becomes a lever once the persona,
     memory and flow prompt grow past that.
   - A turn timer keyed on Sarvam's speech_end, since UserBotLatencyObserver misses turns Silero didn't hear (see
     "Baseline latency").

## Providers
- Sarvam realtime keepalive parameters: `keepalive_timeout` (default None = off) and `keepalive_interval`
  (default 5.0 s), inherited from STTService; the realtime service sends `{"event":"ping"}` and handles `pong`.
  The spike used 10.0 / 5.0. No provider-initiated or idle disconnects and no STT reconnects were logged. On
  cad8ed36 the Mac's network failure stalled both Sarvam sockets with no error: turn 2 never got a final (the user
  turn was closed by a 5 s fallback with no strategy), and both closes went unacknowledged at teardown. A stalled
  provider socket raises nothing, so sub-project 2 needs a watchdog on it.
- Bulbul v3 first byte (SarvamTTSService ttfb p50/p95): 208 / 474 ms (call 9c269627, n=10).
- saaras:v4 STT TTFB p50/p95 at 16 kHz: 880 / 947 ms after the tuning above, measured from Silero's stop, so it
  includes the 500 ms silence window (call 9c269627, n=7). Before the tuning, the turn breakdown showed 1.20-1.32 s
  of transcription (b300aa01). At 8 kHz: identical to 16 kHz in the replay. E8's live call (f6cce9e9, 8 kHz) had
  only two STT samples, 813 and 1314 ms, with correct transcripts; too few for any comparison. Sub-project 2 decides.
- Claude Haiku 4.5 TTFB p50/p95 from the Mac: 720 / 1157 ms (call 9c269627, n=9).
- An LLM failure leaves the caller in dead air. On call f94be8ff the Anthropic key had no credit: the API
  returned 400 "Your credit balance is too low", Pipecat marked the LLM unusable, and the caller heard
  silence until they hung up. The spec's degraded mode (cached apology, fallback model, `provider_error`)
  must cover this.

## Baseline latency (16 kHz input, the turn-taking above, spec §9.7 to be revised)
Source: `server/tests/fixtures/plivo/golden/latency-report.json`, over the eight 16 kHz calls on the adopted turn-taking that ran
normally (9c269627, 96a5c9a2, ea992358, bb112171, fec7b2f5, c3075efb, 45144b27, 3af4c053). It excludes the E1
answer-delay calls, the 8 kHz calls, the outage-hit outbound call and the early caller drops. The report drops the
0.0 s TTFB placeholder Pipecat emits for every service at pipeline start.
- TTFA after pickup (answer webhook → first playAudio) p50/p95: 679 / 1518 ms (n=8). The p95 is one call:
  3af4c053 came 13 s after the tunnel reconnected from an outage, and its WebSocket took 388 ms to arrive (80-110 ms
  on healthy calls). Without it: 679 / 776 ms.
- First bot speech p50/p95: 225 / 308 ms from Pipecat's client-connected event, which fires only after the Sarvam
  sockets connect. From Plivo's WebSocket start message to the first playAudio: 547 / 1130 ms.
- Turn latency (UserBotLatencyObserver) p50/p95: 2692 / 3508 ms over 13 turns. Server-side only; the PSTN and
  tunnel legs add to what the caller hears. The observer times from local Silero's stop, so turns Silero missed
  are not counted: of about 21 caller turns that got a played reply across these calls, 13 were timed (3af4c053:
  2 played replies, none timed).
- Service p50/p95: Sarvam STT TTFB 877 / 1048 ms (n=13), Claude Haiku 4.5 TTFB 908 / 1157 ms (n=23), Bulbul v3
  TTFB 211 / 439 ms (n=31) and TTFA 652 / 953 ms (n=29).
- Before the turn tuning (b300aa01): turn p50 3000 ms over 5 turns; TTFA 1965 ms, of which 1.4 s was the Sarvam
  websocket connect on that call (other first-after-restart calls had 554-798 ms).
- Barge-in (clearAudio with bot_audio_age_ms < 100): 5 in the baseline set (4 on 9c269627, 1 on ea992358), 2 on
  b300aa01.
- Handset: the early calls suggested that on speakerphone the phone's echo suppression mutes the caller while the
  bot talks, so the later calls used earphones. Not measured.

## Experiment call list
| CallUUID | Experiment |
|---|---|
| 3dca5269-a264-4a62-88d3-e8be1791c21b | Task 8 call 1: profile B, local Silero endpointing; bot silent after greeting |
| f94be8ff-5f64-42ec-8e1b-b0348863dfdf | Task 8 call 2: Sarvam server VAD; LLM 400 (no Anthropic credit) |
| b300aa01-3cc1-4bd1-bb1a-d3ebb66f84ed | Task 8 call 3: first full conversation; baseline before turn tuning |
| 9c269627-548c-4a6f-a000-4070bae98c0d | Task 8 call 4: fast partials, 500 ms silence, Sarvam-driven stop; barge-in and backchannel test |
| 23a4c4f7-8976-445f-87fb-9e01eb971b81 | E1 5 s delay: caller cancelled while ringing, 0.09 s after our answer XML went out |
| 3f8e0084-efe7-4b66-9c48-1b0d849b6558 | E1 10 s delay: connected |
| ea25574f-87de-4b70-9502-8f7ea791bdf4 | E1 16 s delay: announcement, released at 14.7 s |
| 04d6bbe2-cae5-4822-b305-c0543221f0c3 | E1 25 s delay: announcement, released at 14.1 s |
| 8d169ef3-9000-4ca0-81ec-1522bd1413bf | E2a 503 answer: fallback_answer_url fetched |
| 96a5c9a2-ff9c-4345-ab4f-96b98fa3059e | E3a our close after 15 s: Redirect runs |
| 68d55992-ba39-4975-8461-672f44d0a4ad | E3b socket never connects: Redirect runs |
| c3075efb-c709-4bb2-910e-d09b6673d92b | E3c engine killed: 7014, call ends |
| ea992358-2cd2-44f5-a59d-003a50674548 | E5 Transfer GET during stream: deferred, never ran |
| bb112171-34df-4ba2-b102-bed1afa1d2eb | E5 Transfer POST during stream: deferred, never ran |
| fec7b2f5-041e-4a83-8d06-9c5764b61167 | E5d Transfer GET then our close: bridged |
| 45144b27-f6b0-4928-8894-d47bd09cc0ad | E5c Transfer GET then REST stream stop: bridged |
| cad8ed36-1e7b-4513-a8c8-f98d0f3e1575 | E7 outbound: answered and streamed; Mac network outage cut it, no hangup webhook |
| 3af4c053-0d12-4f5d-9be0-909b8bc571bc | Owner call-back after E7, 40 s, asked the bot for a transfer; baseline call |
| f6cce9e9-ad17-4284-8205-72d580d64708 | E8 8 kHz input |
| 8fd181fa-b2aa-4af6-8516-9b52a04e837e, c585dd78-387f-49a3-aab0-af9fdf8ca2a2 | caller-side drops at 3 s and 2 s (see Open observations) |
| faea5a34-2ab1-4d1d-ae9b-ca6e55238aa5 | owner retry during E5, 9 s, no experiment |

## Open observations
- Two answered calls ended from the caller's side within seconds: 8fd181fa at 3 s, just after the greeting
  started, and c585dd78 at 2 s. The server logged no error and Plivo records `HangupSource=Caller`. c585dd78 fell
  between two tunnel outages and its WebSocket took 398 ms to arrive, so the tunnel isn't cleared for it. Plivo's
  call debug log (console → Logs → Voice) shows which side sent the BYE. Watch for it on the first deploy.
  (23a4c4f7 is a different case: a cancel while ringing, before any answer.)
- The Mac's network failed three times during Task 9, each an ngrok heartbeat timeout: at 15:37:28 (DNS failures
  until 15:37:44, tunnel back at 15:38:51), at 15:45:26 and at 15:49:32 (both back within a second). The 15:45:26
  outage had already stopped cad8ed36's inbound media at 15:45:06.9 and later lost its hangup webhook. A lost hangup
  webhook is a real production case: the platform must reconcile call state from the CDR (GET /Call/{uuid}/) when
  the hangup webhook never arrives.

## Consequences
- Dev uses ngrok with no --region; the tunnel lands in `in` and Plivo accepts media through it.
- Spec §9.7 changes: the default PSTN profile uses Sarvam server endpointing (`stream_type=fast`,
  `silence_duration_ms=500`), not local Silero boundaries. Silero at the tested settings on upsampled phone audio
  must not end turns. Sub-project 2 can re-test local VAD (other settings, 8 kHz input, more callers and handsets)
  before relying on it.
- Sub-project 2 owns the open items under "Turn-taking on PSTN audio", point 6, and the provider-socket watchdog.
- An end-call tool is needed: on b300aa01 the caller said "ठीक है phone काट दो" and the bot could only reply.
- Answer-path budget: the answer webhook must return XML well inside 10 s. The measured limit is 10-14 s, set
  upstream of Plivo, and a miss costs the caller a "number unavailable" announcement with no fallback. Until the
  answer XML returns, the caller hears silence, not ringing, so every second of prepare_call is dead air. The spec's
  1.8 s hard cap on prepare_call in the answer webhook leaves ample margin; it must stay a hard cap.
- fallback_answer_url is proven only for an HTTP 503 answer. Other failures (refused connection, TLS error, a 200
  with invalid XML) weren't tested, and a slow answer is released upstream before Plivo would fall back. It still
  belongs on production Applications (static XML, GET, spec §9.2); dev keeps none (spec §4.6.1).
- The human hand-off (spec §6.1 step 10) is a REST Transfer followed by ending the stream: the engine closes its own
  WebSocket, or calls `DELETE /Call/{uuid}/Stream/`. A Transfer alone didn't run while a keepCallAlive stream was up.
- The trailing `<Redirect>` is a fallback only for failures where something is still up to serve it. When the engine
  host died, a Redirect pointing at that host failed with 7014 and the call dropped. It must point at a different,
  always-up target (the api service behind the ALB, or static XML), and the stalled-answer watch stays.
- The media WebSocket's upgrade signature must be validated (sub-project 1c/2). The spike didn't do it, so the
  signed URL and header set are still to be confirmed.
- Default API base: `https://api.plivo.com/v1/Account/{auth_id}/` for the India-region org.
- Hangup webhooks can be lost (tunnel or network outage); call state needs a CDR reconciliation path.
- Open until E6 runs: which signature header and token to check for webhooks on subaccount numbers.
- Dev has no trailing `<Redirect>` (plan 1c): the tunnel, engine and api share one Mac and one ngrok endpoint,
  so no always-up target away from the engine exists, and an engine killed mid-call in dev drops the call.
  Deployed environments point the Redirect at the api target group (sub-project 6).
- Subaccount signer (plan 1c): the engine checks `X-Plivo-Signature-V3` with the number's carrier-account
  token and ignores `-Ma-V3`; E6 decides the subaccount signer before any tenant number moves to a
  subaccount.

## 1c acceptance call (`2026-10-02`)

- Call `01a0fb26-86cb-7df2-b1b1-fe1f2264922a` (CallUUID `2bd37ab9-b5cd-4c32-bc86-c2259382a42b`), about 85 s of Hindi and Hinglish ending through `end_call`
  (`ended_reason=callee_request`), with 2 barge-ins recorded as `clear_audio` with `barge_in: true`; three
  assistant turns are marked interrupted. The disclosure played from the prerendered cache (`disclosure_played`, no
  cache miss); the stereo 8 kHz recording uploaded with the `kahiye-retention=90d` tag; postcall done; slot released
  `completed`.
- Media WebSocket upgrade: `X-Plivo-Signature-V3` is signed over the `http://` upgrade URL as a GET with no
  parameters (Step 1: `control: ok`, `http v3: 17/17, http ma: 17/17`, every other scheme 0/17); the engine's
  `WS_SIGNED_SCHEME` was switched from `https` to `http` (f10072d) and no upgrade was refused on the call.
- CDR (`GET /Call/{uuid}/`): fields include `bill_duration`, `billed_duration`, `call_duration`,
  `hangup_cause_code`, `end_time`; `billed_duration` (90) equals the hangup webhook's `BillDuration` (90), while
  `bill_duration` (84) is the unrounded duration. Hangup cause on an `end_call` hangup: 4010.
- Measured: `answer_webhook_ms` 65, `ttfa_ms` 426, `turn_p50` 2151, `turn_p95` 2405 (server-side).

## Open for the 1d acceptance call (plan 1d)

- The Make Call 201 body's keys (plan 1d reads `request_uuid` only and logs the key list as
  `response_keys`).
- Whether the answer's `RequestUUID` equals its `CallUUID` (E7 saw them equal on one call); the platform
  stores both and looks a call up by either.
- The token hangup's `CallStatus`, `HangupCauseName` and `HangupCauseCode` for a declined and an unanswered
  call. Plan 1d's fixtures are synthesised from Plivo's documentation (`busy`, `no-answer`, `timeout`, a
  `Rejected` cause name), because E7 lost its hangup webhook.
- The Make Call non-2xx body: plan 1d assumes `{"api_id", "error": "<message>"}` with no parameter echo
  (the pinned plivo SDK parses it so); no 4xx body has been captured.
- Where over-concurrency surfaces: Plivo documents HTTP 403 with body
  `{"error": "Concurrency Limit Breached"}` on Make Call (429 is the API rate limit) and cause 5030 on the
  token hangup; plan 1d treats a 429, that body on any status, and the hangup 5030 as the 5030 back-off. The
  live status and exact body are unobserved. Cause 5030 reaches the token hangup for a call Make Call accepted
  and Plivo then dropped at dial time, and that hangup can arrive before the worker has processed the 201
  (plan 1d guards the race).
- Whether the Application's `/plivo/hangup` also fires for a Make Call leg (plan 1d answers it 200 with
  `hangup_for_unknown_number` and changes nothing).
- Whether the greeting is heard in full and the recording notice unclipped when the callee says "hello?"
  first, including when the hello's transcript lands after `wait_s` (1.5 s), where a late user-turn
  interruption can still cut the greeting (plan 1d Task 11: the opener waits for the aggregator's
  `UserStoppedSpeakingFrame`, so a hello that ends the wait sends no `clearAudio` on the disclosure).

## 1d acceptance call (2026-10-06)
- Call `01a1105c-2710-7e81-965f-92cf60b13eca` (RequestUUID `4867c22f-b7d4-4e97-99a7-b09ef9354a7c`, CallUUID
  `4867c22f-b7d4-4e97-99a7-b09ef9354a7c`; equal: `t`), placed by `make call` from kahiye-dev-1, 128 s of Hindi
  and Hinglish (11 user turns, 10 replies) ending `callee_request` through `end_call`, with 2 barge-ins.
  Disclosure from the cache, recording uploaded, postcall done, slot released `completed`; 150 billable
  seconds, cause `4010` (`End Of XML Instructions`, `CallStatus=completed`).
- Make Call 201 body keys: `["api_id", "message", "request_uuid"]`.
- Outbound answer: the bind on `CallUUID` held and the media upgrade was signed over `http://`
  (`ws_signature_invalid`: 0). The answer's `From`/`To` were not logged.
- Not connected (Step 6): declined → `CallStatus` `busy`, `HangupCauseName` `Rejected`, `HangupCauseCode`
  `3020` (recorded `busy` by the documented mapping; the mapping now checks the `Rejected` cause name first, so
  a decline is `callee_rejected`); unanswered → `no-answer`, `Ring Timeout Reached`, `6010` (`no_answer`).
  Both `billable_seconds` 0, slot `not_connected`, `hangup_recorded` with `"status": "dialing"`. The
  `REJECTED` and `RING_TIMEOUT` fixtures carry the captured values.
- The Application's `/plivo/hangup` for a Make Call leg: 0 `hangup_for_unknown_number` lines; it does not fire.
- Over-concurrency: not observed; the Make Call non-2xx body: not observed. Both stay open.
- Caller ID and agent: `from_dev_number` `t`, `inbound_agent` `t`.
- Disclosure start: not judged on the handset; stays open. `interruptions` 2, both true barge-ins (bot audio
  12 ms and 38 ms old); the other eight `clearAudio`s came 185 ms or more after the bot's last audio and were
  not counted.
- Measured: `answer_webhook_ms` 24, `ttfa_ms` 2054 (including up to 1.5 s of `wait_for_user`), `turn_p50`
  2069, `turn_p95` 6007. The p95 is above 1c's 2.4 s and goes to sub-project 2's tuning.
- `kahiye smoke-call`: `call 01a11061-9a73-7e53-92ac-3045f3a3c91a status ended ended_reason callee_request
  user_turns 2 ttfa_ms 2223`, exit 0, `requested_by_kind=system`, key `smoke-…`.
- Dev network: three earlier outbound calls and three inbound calls the same day heard almost none of the
  callee. A temporary per-second count of Plivo media messages showed 3-50 a second (about 19 on average,
  50 expected) carrying near-silent payloads, while the Mac's connection measured 10-15% packet loss and
  1.8 Mbps downlink. After the Mac moved to a healthy connection (0% loss, 65 Mbps down) the stream ran at a
  steady 50 a second and the call above passed. A dev engine behind home broadband can lose the callee
  without any error; deployed engines sit in ap-south-1.

## Closed by sub-project 2 (plan 2)

- "Turn-taking on PSTN audio", point 6:
  - backchannel-aware start: the `min_words.ignore: backchannels` lever (plan 2 Task 13); keep or drop in ADR 0004;
  - the interruption before the TTS reconnect: the `tts.interrupt_first` lever with the stale-audio test (Task 13);
    keep or drop in ADR 0004;
  - sentence aggregation: the `tts.text_aggregation`, `tts.min_buffer_size` and `reply.short_first_sentence`
    levers (Tasks 2, 6); keep or drop in ADR 0004;
  - TTS keep-warm on the Bulbul socket: not built; Pipecat 1.12 already pings the socket every 20 s, and the
    measured cost is the reconnect after an interruption, tested as `tts.interrupt_first`; TTS ttfb p95 is in ADR
    0004's lever table;
  - LLM TTFB: prompts stay below Haiku 4.5's 4,096-token cache minimum, so caching is not a sub-project 2 lever;
    the Anthropic-direct versus Bedrock TTFT table is in ADR 0006;
  - a turn timer keyed on Sarvam's `speech_end`: every turn writes `turn_timing {latency_ms, ended_by,
    speech_end_to_final_ms, fallback}` (Tasks 12, 14).
- Providers: the stalled-socket watchdog is `KahiyeSarvamSTT`'s stall rule (no server message for 10 s while
  audio flows) with two reconnects at 0.5 s and 1.0 s before the switcher sees it unusable (Task 17); the 8 kHz
  arm is decided in ADR 0005; an LLM failure plays the filler and falls back, and a second failure plays the
  cached apology and ends with `provider_error` (Tasks 7-8; drills in plan 2 Task 19).
- 1d open items: the disclosure start when the callee's `hello?` ends the wait is recorded in ADR 0004 from the
  `wait_s` calls; the Make Call non-2xx body and where over-concurrency surfaces are carried to sub-project 7
  (ADR 0007).
- Dev network: live sessions start with the network preflight in `docs/runbooks/real-line-calls.md`, and every
  call records `media_in_per_s_p5` and a `media_rate_low` event, so a lossy session is excluded from the
  comparison.
- Plivo unknowns (transfer path, L16 16 kHz, concurrency scope): ADR 0007. E6 stays open.
