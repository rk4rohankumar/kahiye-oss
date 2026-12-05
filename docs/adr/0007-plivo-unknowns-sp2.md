# ADR 0007: Plivo unknowns closed in sub-project 2

- Status: Accepted
- Date: 2026-10-20
- Deciders: Rohan Kumar
- Evidence: ADR 0001 ("Stream end and hand-off (E3, E4, E5)", "1d acceptance call"); Plivo support's written answer to
  the concurrency ticket sent in plan 2 Task 19 Step 1 (answered 2026-10-08; the ticket id was not given)

## Context
Spec §15 2 lists three Plivo unknowns and asks that each is closed by a committed fixture or an ADR: REST Transfer
versus Redirect-after-Stream for agent transfers, L16 16 kHz playback, and whether the 50-call / 2-CPS limit
applies per account or per subaccount (which sets `carrier_accounts.pacing_key`, a helpline go-live gate, §15.1).

## Decision
1. **Agent transfers use REST Transfer, then end the stream.** ADR 0001 E3/E5: a REST Transfer
   (`POST /Call/{uuid}/`, `legs=aleg`) during a `keepCallAlive` stream is accepted (202) but deferred until the
   stream ends; closing our WebSocket (fec7b2f5) or `DELETE /Call/{uuid}/Stream/` (45144b27) made Plivo fetch the
   transfer XML in the same second, dial the second phone and bridge it. Redirect-after-Stream stays the
   post-answer human fallback (the trailing `<Redirect>`, spec §6.1 step 10), not the agent transfer path. Spec
   §9.6 already says this. The live proof that a transfer reaches a second real phone moves to sub-project 3,
   whose `transfer_to_human` done-when requires it (plan 2 Ruling 48, spec amendment in Task 18).
2. **L16 16 kHz is not pursued.** Callers reach Plivo over G.711 narrowband PSTN legs, so a 16 kHz stream carries
   no extra caller information; the 16 kHz versus 8 kHz WER was not measured (ADR 0005). Re-open only if a later
   sub-project's WER shows narrowband audio is the bottleneck on a wideband (HD voice) leg (spec D8).
3. **Concurrency and CPS scope.** Plivo support answered in writing on 2026-10-08 (ticket id not given): the 50
   concurrent channels and 2 outbound CPS apply at the parent-account level, shared by the main account and all
   subaccounts, not per subaccount; inbound PSTN calls count toward the same pool, and concurrency counts active
   calls including ringing and connecting, across Voice API and SIP trunking. Source cited by Plivo:
   https://www.plivo.com/docs/voice/concepts/account-limits. So `pacing_key` is the parent account's auth id for
   every carrier account, now the confirmed reading and not only the conservative one; the written answer is
   recorded here as the helpline go-live gate item (§15.1) evidence.
4. **Over-concurrency surfaces (Plivo's answer, not yet observed live).** Make Call at the limit returns HTTP 403
   with body `{"api_id": "...", "error": "Concurrency Limit Breached"}` and no call UUID, no hangup callback and
   no log entry; a call accepted into the CPS queue and dropped at dial time gets hangup cause 5030 "Concurrency
   Limit Breached". The code already handles both (`rest.py` treats a 429 or that body on any status as
   `CarrierConcurrencyError`, pinned by `test_plivo_make_call`; 5030 on the token hangup is the back-off).
   Sub-project 7's campaign dialling is the first load that can observe them live and captures both as fixtures.
   E6 (subaccount signatures and hangups) stays open until the first tenant subaccount.

## Consequences
- Sub-project 3 builds the adapter's `transfer` as REST Transfer followed by ending the stream, and proves it on a
  real call.
- No L16 serializer is built; the 8 kHz μ-law stream stays (spec §9.3).
- `pacing_key` keeps its seeded value; a changed answer from Plivo is a data change on `carrier_accounts`, not a
  code change.
