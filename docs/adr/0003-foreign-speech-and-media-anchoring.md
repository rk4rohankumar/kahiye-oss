# ADR 0003: Foreign speech providers and Indian media anchoring

- Status: Proposed (awaiting Plivo's written answer)
- Date: <fill: date sent>
- Deciders: Rohan Kumar

## Context
Spec §9.9 and D6 keep foreign speech fallbacks (Deepgram STT, ElevenLabs TTS) disabled until Plivo confirms
in writing whether sending call audio to a speech API hosted outside India, from a server in India, falls
under TRAI media anchoring (which applies to call legs) or only under DPDP cross-border rules.

Sub-project 1a showed the anchored path works: every call through the Indian ngrok edge was accepted
(`RouteType=Domestic_Anchored`, `ComplianceStatus=accepted`, no 4590 or 2070; ADR 0001). The spike's LLM,
Claude Haiku 4.5, already receives transcribed text (not audio) from outside India. That is a DPDP
cross-border question for the privacy notice and the tenant contract, not a media-anchoring one, so it is not
part of the question below.

## Question sent to Plivo support (ticket <fill: id>, <fill: date>)
> Our India-region account streams call audio over Plivo Audio Streaming (bidirectional WebSocket,
> keepCallAlive) to our own server hosted in India (AWS ap-south-1). The server transcribes and synthesises
> speech with Indian providers by default. As a failover only, it may send the audio to a speech-to-text or
> text-to-speech API hosted outside India, while the call legs and the WebSocket stay anchored in India.
> 1. Does this failover path violate Plivo's or TRAI's media-anchoring requirements for Indian calls?
> 2. Are there Plivo-side restrictions on where the WebSocket endpoint may be hosted for +91 calls
>    (for example, must it be in India)?
> 3. Is there any documentation you can point us to?

## Answer
<fill when it arrives; until then the Decision below stands>

## Decision
Foreign speech fallbacks stay off for every tenant until this ADR records Plivo's answer (spec §9.9). An
`india_only_processing` tenant keeps them off regardless.
