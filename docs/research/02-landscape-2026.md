# Multi-tenant, India-first AI voice-calling SaaS: landscape brief

Date: 2026-09-26. Audience: the architect of the new platform.

**Product in scope.** A generic, per-tenant-configured voice agent for inbound and outbound phone calls. At the start of each call it fetches the callee from the tenant's CRM and picks a personality and role for that callee. It then holds a real-time multilingual conversation (Hindi, Hinglish, regional languages) with tool calls, and writes the outcome back to the CRM. Typical use cases are outbound recruiting calls, customer check-ins and an inbound helpline.

**How this brief was made.** It combines six research lanes (frameworks, managed platforms, Indian telephony, Indian STT/TTS, LLMs for voice, SaaS domain model) and one regulation lane, and each lane's load-bearing claims were fact-checked separately. Where a fact-check refuted or tightened a claim, the corrected wording is used here. The session's web-search budget ran out early, so almost everything comes from official pages, docs, PDFs, pricing pages and APIs fetched directly. There is very little third-party corroboration, and vendor claims are vendor claims.

**Conventions.**
- Every source was seen on **2026-09-26** unless another date is given. Page dates are quoted where the page shows one.
- INR→USD uses **₹88/$**, an assumed rate (UNVERIFIED).
- Model and product names are as vendors listed them on 2026-09-26.
- "UNVERIFIED" means the claim was not confirmed on an official page during this research.

---

## 1. TL;DR

**Recommendation: build.** Build the system as a **cascaded pipeline** (streaming STT → text LLM with tools → streaming TTS) on **Pipecat**. Own the tenancy, CRM, persona-routing and compliance layers yourself. Anchor all call media in India.

### Recommended default stack

| Layer | Default | Main fallback / alternative | Why |
|---|---|---|---|
| Orchestration | **Pipecat 1.12.0** (BSD-2, released 2026-09-26; 1.0 shipped 2026-04-14). Run it on **Pipecat Cloud `ap-south` (Mumbai)** at first, and self-host on AWS Mumbai once volume passes roughly 60–70k min/month | LiveKit Agents 1.8.3 on LiveKit Cloud, India region | Your team already has Pipecat code. Pipecat ships Exotel and Plivo serializers, Sarvam `saaras:v4` realtime STT (1.11.0), Smart Turn v3.2 running locally (includes Hindi and Marathi, about 65 ms), and per-call config through `args.body` |
| Telephony | **Plivo India** (org created in the Mumbai data region), using its bidirectional WebSocket `<Stream>` | **Exotel** AgentStream, behind the same carrier interface | Plivo publishes INR prices (₹0.38/min in and out, ₹200/month per DID, streaming included). It has an India-only Compliance API, a Reseller type that takes one KYC application per tenant, and subaccounts, so tenants can be onboarded programmatically. Exotel's prices are unpublished and per-tenant KYC is undocumented |
| STT | **Sarvam `saaras:v4`** over streaming WebSocket (`mode=codemix`, keyterms) | Deepgram `flux-general-multi` with Hindi and English hints | Hosted in India, ₹30/hour (about $0.0057/min), 23 language codes, vendor-reported first token under 150 ms |
| TTS | **Sarvam Bulbul v3**, streaming, native mulaw at 8 kHz | ElevenLabs `eleven_flash_v2_5` (ulaw_8000); Cartesia Sonic 3.6 | ₹3 per 1k characters. Top preference score at 8 kHz in a Josh Talks listening study that Sarvam published and calls independent. Voice cloning (API since 2026-09-01) makes per-tenant persona voices possible |
| LLM | **Claude Haiku 4.5** today. Plan the move to **Claude Sonnet 5 at low effort** | GPT-6 Luna through the Responses API, or gpt-5.4-mini. Use `sarvam-105b-conversations` for tenants that need processing inside India | Haiku 4.5 is the fastest Claude (0.70 s TTFT per Artificial Analysis). Its retirement floor is 2026-10-15 and it has no successor. Its 4,096-token cache minimum is awkward for short voice prompts. Sonnet 5 costs $2/$10, has a 1,024-token cache minimum, and is supported until at least 2027-06-30 |
| Persona and role selection | Your own **RoutingPolicy**, evaluated before the call from the CRM prefetch | — | This is the product's core differentiator. No managed platform offers it declaratively (§8.4) |

### Cost, variable only (§2)

- **Build, Haiku 4.5:** about **$0.042/min**, roughly **$435/month at 10k min** and **$4.3k/month at 100k min**.
- **Build, Sonnet 5:** about $0.048–0.051/min.
- **Managed platforms serving India:** about **$0.09–0.16/min**, roughly $0.9k–1.6k/month at 10k and $9k–16k/month at 100k.
- **Bolna** (Indian hosted platform): lists 4.2–6¢/min.

### Strongest alternative: LiveKit Agents on LiveKit Cloud (India)

Keep the same speech and LLM choices, and connect over SIP trunks to Plivo Zentrunk or Exotel Dynamic SIP.

What LiveKit offers here:
- Agents deploy in `ap-south` (Mumbai).
- The SIP region endpoint is `{sub}.india.sip.livekit.cloud`.
- `destination_country=in` originates outbound calls from Hyderabad or Mumbai.
- Exotel is listed as a "tested" SIP provider, but there is no Exotel guide.
- Multi-agent handoffs map well onto persona switching.
- Apache-2.0 licence.

It costs about the same (about $0.044–0.045/min). Choose it if you want SIP-native features (REFER, warm transfer, DTMF) and a managed media plane more than you want to reuse your Pipecat and Exotel code.

**If you must buy instead of build:** ElevenLabs Agents. It is the only managed platform with a native Exotel integration (Mumbai cluster) **and** an India data-residency option (Enterprise). It costs about $0.09–0.105/min all-in. Its limits are that persona selection works only by overriding the prompt, voice, language and LLM (it cannot switch agent), and it has no sub-tenant API.

### Why build, not buy
1. **India forces you to own infrastructure anyway.**
   - TRAI media anchoring requires SIP and media to terminate in India. Plivo rejects calls that violate it with hangup cause 4590, and it lists Vapi as not supported for Indian numbers.
   - Vapi hosts only in the US and EU, and Retell only in the US.
   - Senders must declare A2P use (reg 4). Numbers need per-tenant KYC and DLT registration, and you need a consent ledger.
   - None of the five major platforms documents any TRAI feature.
2. **Cost:** about 2–3.5× cheaper per minute.
3. **Persona-per-callee is the product.** Managed platforms offer only call-start hooks with 7.5–10 s budgets (Vapi, Retell, Synthflow) or override-only switching (ElevenLabs).
4. **Reselling to tenants is poorly served.**
   - Retell has no API to create workspaces.
   - Vapi's org endpoints are missing from its public OpenAPI.
   - ElevenLabs has no sub-tenant API.
   - Synthflow has subaccounts, but it offers no Claude, starts at $30k/year, and **removed in-product Stripe rebilling on 2026-09-15**.
5. **Indic speech:** Vapi has no native Sarvam integration. Pipecat and LiveKit both support Sarvam `saaras:v4`.

### Dates to plan against

TCCCPR dates count from Gazette publication. The Gazette date is UNVERIFIED; the dates below assume it is the same as TRAI's 18-Sep-2026 release.

| When | What |
|---|---|
| ~18-Oct-2026 | Most TCCCPR (Third Amendment) 2026 provisions start (30 days after Gazette): new consent, relationship and service-call definitions, and AI-flagging |
| 2026-10-15 (floor) | Haiku 4.5 cannot retire before this date. Anthropic gives at least 60 days' notice and none was posted by 2026-09-26, so the **earliest real retirement is about late Nov 2026** |
| ~8-Nov-2026 | Operators must finish Phase-I 1601-series onboarding (utilities and logistics only) |
| 13-Nov-2026 | DPDP Rule 4 (Consent Managers) takes effect |
| **~17-Nov-2026** | **Reg 4 A2P declaration takes effect: undeclared A2P calls count as UCC.** The reg 35A A2P termination charge (up to ₹0.05/min) also starts |
| ~17-Dec-2026 | The 90-day items start (Annexure: appeals, complaint and AI corroboration) |
| 13-May-2027 | The bulk of DPDP obligations apply (notice, security, 72-hour breach report, retention, rights, cross-border) |

### Top risks
- **Exotel audio format.** Some integration notes say "mulaw 8k". Exotel's docs, its official GitHub repo and Pipecat's serializer all say **16-bit little-endian PCM** at 8, 16 or 24 kHz. Verify the format before integrating.
- **No independent Hinglish or 8 kHz benchmark exists** for any STT, TTS or LLM. Build an in-house eval of about 100 real call scripts from the target use case before committing.
- **A shared caller-ID pool is an outage risk for every tenant.** TRAI enforcement is by KYC: one bad tenant can get every trunk under the platform's KYC barred.
- **Haiku 4.5 lifecycle** (see the dates above).

---

## 2. Build vs buy

### 2.1 Cost model

**Assumptions.** These are mine; change them to fit your traffic.
- Average call is 3 minutes. Plivo bills in **30-second pulses** on both the Voice API and SIP, which adds about 8% to telephony minutes.
- About **450 TTS characters per call-minute** (about 900 chars/min of speech at about 50% agent talk time; UNVERIFIED).
- LLM traffic is 5 turns per minute, each with about 4K input tokens (about 3.5K of them cached) and about 60 output tokens.
- 5 DIDs at 10k min/month and 20 DIDs at 100k.
- The A2P termination charge (reg 35A) is shown at its ₹0.05/min ceiling. It is an operator-to-operator charge, and whether carriers pass it through is UNVERIFIED.
- Engineering and ops salaries are excluded.

**Per-minute components, build path**

| Component | Choice | $/min | Source |
|---|---|---|---|
| Carrier | Plivo ₹0.38/min × 1.08 pulse factor | 0.0047 | [Plivo IN pricing](https://www.plivo.com/voice/pricing/in/) |
| A2P termination (ceiling) | ₹0.05/min | 0.0006 | [TRAI reg 35A](https://www.trai.gov.in/sites/default/files/2026-09/Regulation_18092026.pdf) (18-Sep-2026) |
| STT | Sarvam ₹30/hr | 0.0057 | [Sarvam pricing](https://www.sarvam.ai/api-pricing) |
| TTS | Sarvam Bulbul v3, ₹3/1k chars × 450 chars | 0.0153 | same |
| LLM | Haiku 4.5, cached (Sonnet 5: ~0.012–0.015) | 0.006 | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Agent hosting | Pipecat Cloud agent-1x, active | 0.010 | [Pipecat Cloud pricing](https://www.daily.co/pricing/pipecat-cloud/) |
| **Total** | | **≈0.042** | |

The LLM share is small next to STT, TTS and hosting. **Choose the LLM on latency and tool accuracy, not on token price.**

### 2.2 Monthly cost at 10k and 100k minutes

| Option | $/min (variable) | 10k min/month | 100k min/month | Notes |
|---|---|---|---|---|
| **Build: Pipecat Cloud ap-south + Plivo + Sarvam + Haiku 4.5** | ~0.042 | **~$435** | **~$4,275** | Pipecat Cloud has "unlimited" concurrency and charges nothing for WebSocket telephony. Optional reserved warm agents cost $0.0005/min each, about $22/month per agent |
| Build: same stack with Sonnet 5 | ~0.048–0.051 | ~$490–520 | ~$4.8k–5.1k | Sonnet 5 generates about 30% more tokens for the same text than Haiku 4.5 (tokenizer) |
| Build: Pipecat self-hosted on AWS Mumbai | ~0.034 + compute (ESTIMATE $0.002–0.004) | ~$750 (a fixed HA baseline of ~$400 dominates; ESTIMATE) | ~$3,900 | Break-even against Pipecat Cloud is about 60–70k min/month, before counting ops labour. Compute figures are my estimate, UNVERIFIED |
| Build: LiveKit Cloud + SIP to Plivo | ~0.032 + platform | ~$455 (Ship: $50 covers 5k agent and 5k SIP minutes; overage is $0.01 agent + $0.004 SIP) | ~$4,425 (Scale: $500 covers 50k; overage $0.01 + $0.003) | [LiveKit pricing](https://livekit.com/pricing). Ship allows 20 concurrent sessions, Scale up to 600 |
| Buy: ElevenLabs Agents + Exotel or Plivo | 0.08 + LLM (~0.006–0.02, charged at ElevenLabs' rates, UNVERIFIED) + carrier ~0.0053 ≈ **0.091–0.105** | ~$910–1,050 | ~$9.1k–10.5k before Enterprise discount | [ElevenLabs Agents pricing](https://elevenlabs.io/pricing/agents). India residency needs Enterprise. Burst is $0.16/min |
| Buy: Vapi (reference only; not viable for Indian numbers, see §4) | 0.05 + STT ~0.01 + LLM 0.008–0.045 + TTS 0.015–0.024 + carrier ≈ **0.088–0.134** | ~$880–1,340 (+$29 Core) | ~$8.8k–13.4k (+ Pro at a $999/month minimum if you need 30 concurrent lines or 10 orgs) | [Vapi pricing](https://vapi.ai/pricing) |
| Buy: Retell with BYO SIP | 0.055 + TTS 0.015–0.04 + LLM 0.025 (Claude 4.5 Haiku)–0.064 (Claude 5 Sonnet) + carrier ≈ **0.10–0.164** | ~$1,000–1,640 | ~$10k–16.4k | [Retell pricing](https://www.retellai.com/pricing). Prompts over 4k tokens scale the billed duration by prompt tokens ÷ 4,000. Concurrency beyond 20 costs $8/month per slot |
| Buy: Bolna, hosted (India-native reference) | 0.042 (pilot) to **0.06** (standard, ₹5.52) | ~$500 (pilot pack: 12k min for $500) to $600 | ~$6,000 at list price (enterprise price UNVERIFIED) | [Bolna pricing](https://www.bolna.ai/pricing). 30-second pulses; the pilot caps concurrency at 25. Whether list prices include telephony is UNVERIFIED |

**Reading the table.**
- At **10k min/month** the build saves only about $500–1,000/month. Cost alone does not justify building at that volume; control and India fit do.
- At **100k min/month** the saving is about $5k–12k/month.
- Buying does **not** remove most of the work. Tenant management, CRM connectors, persona routing, consent and DLT workflows, and billing sit on top of any runtime you choose.

**Concurrency sanity check (assumption).** Suppose calls fall only between 10:00 and 21:00 on 26 days a month, about 17k wall-clock minutes. Then 100k min/month means about 6 concurrent calls on average and about 20–25 at peak. That fits Plivo's default of 50 concurrent calls and 2 CPS, hard-enforced since 2026-04-20. It exceeds LiveKit Ship's cap of 20.

### 2.3 Qualitative comparison

| | Build on Pipecat (or LiveKit) | ElevenLabs Agents | Vapi | Retell |
|---|---|---|---|---|
| **Control** | Full control of the pipeline, turn-taking, prompts, tools, data and failover | Agent config plus overrides; LLM picker; custom-LLM endpoint | Assistant/Squad config; BYO keys; custom transcriber, voice and LLM hooks | Agent + response engine; custom LLM over WebSocket |
| **India telephony** | Exotel and Plivo serializers; Pipecat Cloud has a native Exotel WebSocket endpoint and a Mumbai region; LiveKit has an India SIP region | **Native Exotel** (Mumbai `api.in.exotel.com` and Singapore clusters) plus SIP; the India SIP URI needs the India deployment | Only US and EU regions; no Exotel or Sarvam in its OpenAPI; **Plivo lists Vapi as not supported for Indian numbers** | Hosting is US only, with no EU or India residency. Retell sells only US/CA numbers. Those numbers *can* call India ($0.15/min via Twilio, $0.25 via Telnyx), but with a foreign caller ID. You need custom SIP for +91 numbers |
| **Indic speech** | Sarvam STT/TTS/LLM, Smallest, Gnani (LiveKit), ElevenLabs, Deepgram | Eleven v3 covers 9 Indic languages; `hinglish_mode` flag; Scribe | Deepgram multi, Google, Azure; no Sarvam | hi-IN broad; ta, kn and mr partial; no te, bn, gu or ml |
| **Per-call persona selection** | Any logic you like, before dialling (outbound) or during the carrier's answer handling (inbound) | Initiation webhook **overrides** prompt, LLM, first message, language, voice and ASR keywords; **cannot switch `agent_id`**; timeout undocumented; a failure can block the call | `assistant-request` returns an assistant, transient assistant, squad or transfer. **Fixed 7.5 s end-to-end** limit | Inbound webhook `override_agent_id` + `agent_override` + dynamic variables; 10 s default per attempt, 3 attempts, then the default agent |
| **Multi-tenant support** | Build it yourself (you need your own tenant model anyway) | Workspaces and service accounts; no sub-tenant API | Orgs at $20/org/month with pooled concurrency; `/org` endpoints are absent from the public OpenAPI | Workspaces isolate everything, but there is **no API to create them**; Retell recommends a single workspace with tenants in your own DB |
| **Lock-in** | Low: BSD-2/Apache-2.0 framework, your data, swappable providers | Agent configs, batch tooling and numbers live in ElevenLabs | Assistant/Squad formats; Workflows were retired on 2026-08-18 (forced migration) | Retell LLM/flow formats; the legacy SIP endpoint is removed 2026-09-30 (forced change) |
| **Time to first call** | You already have Pipecat and Exotel code | Days | Days | Days |

### 2.4 Verdict
**Build.** India-specific needs dominate here: media anchoring, per-tenant KYC and DLT, A2P declaration, the consent ledger, Sarvam speech and India data residency. So does the product's core feature (callee-driven persona routing) and its business model (reselling to many tenants). All of these favour owning the runtime.

Optional hedge: keep the call-runtime behind an interface, so that a tenant who insists on a managed runtime could be served by ElevenLabs Agents (native Exotel, India residency) later. Do not build that second runtime until someone asks for it.

---

## 3. Build-your-own frameworks

Version and date data comes from the PyPI JSON API, the npm registry and the GitHub REST API, all queried 2026-09-26.

### 3.1 Pipecat (Daily)

**Maturity**
- Repo: https://github.com/pipecat-ai/pipecat. BSD-2-Clause, 15,890 stars, pushed 2026-09-26.
- `pipecat-ai` **1.12.0** was uploaded 2026-09-26 ([PyPI](https://pypi.org/pypi/pipecat-ai/json)). Earlier milestones: 1.0.0 on 2026-04-14, 1.5.0 on 2026-07-04. Needs Python ≥3.11.
- It ships about one minor release a week: 1.8.1 (Aug 27), 1.9.0 (Sep 11), 1.10.0 (Sep 12), 1.11.0 (Sep 18), 1.12.0 (Sep 26) ([releases](https://github.com/pipecat-ai/pipecat/releases)).
- Recent release notes:
  - 1.11.0 added Sarvam `saaras:v4` realtime STT.
  - 1.12.0 made TTS sentence aggregation follow the language setting, and added an IPA pronunciation transform, frame-level interruptibility and an eval/judge framework.
  - 1.10.0 added support for Anthropic SDK 1.x and MCP SDK 2.x.
  - 1.9.0 added a latency-breakdown timeline.

**Pipecat Flows**
- `pipecat-ai-flows` 1.4.0 was released 2026-07-05.
- A conversation is a graph of nodes, where "each node focuses the LLM on a single task with only the tools it needs".
- You can define a flow declaratively (YAML/JSON with `initial_node`, `nodes`, `global_functions`, `task_messages`, `pre_actions`) or build it in Python at runtime with `NodeConfig`. There is also a visual editor at flows.pipecat.ai.
- Flows needs a text LLM with function calling, so it does **not** work with speech-to-speech models ([docs](https://docs.pipecat.ai/pipecat/flows/introduction.md), [config](https://docs.pipecat.ai/pipecat/flows/flow-configs.md)).

**Transports and telephony**
- Transports: SmallWebRTC (self-hosted P2P), Daily, LiveKit, and a FastAPI WebSocket server.
- Core serializers: **exotel, plivo**, twilio, telnyx, vonage, genesys.
- Community serializers, which Pipecat "does not test or officially support": **Acefone** (Indian), **AwaazAI** (Indian), asterisk, bandwidth, wavix.
- **The Exotel serializer** uses 16-bit linear PCM at 8 kHz by default (set with `exotel_sample_rate`) and resamples automatically. **It has no automatic call termination**: there is no `auto_hang_up` and no REST hangup call when the pipeline ends, so you must end calls yourself through Exotel's API. This was checked against the source on main ([docs](https://docs.pipecat.ai/server/services/serializers/exotel), [source](https://raw.githubusercontent.com/pipecat-ai/pipecat/main/src/pipecat/serializers/exotel.py)).
- **The Plivo serializer** uses 8 kHz μ-law, hangs up automatically by default, and supports DTMF ([docs](https://docs.pipecat.ai/server/services/serializers/plivo)).
- `parse_telephony_websocket()` detects Twilio, Telnyx, Plivo or Exotel from the first WebSocket messages ([source](https://raw.githubusercontent.com/pipecat-ai/pipecat/main/src/pipecat/runner/utils.py)).

**Indic services**
- Sarvam STT, TTS and LLM are all supported.
- `SarvamSTTService` covers `saaras:v3` and `v4`. `SarvamRealtimeSTTService` covers `saaras:v3-realtime` and `v4` with server-side endpointing.
- It supports 13+ languages and the transcribe, translate, verbatim, translit and **codemix** modes, and settings can be changed mid-call ([docs](https://docs.pipecat.ai/api-reference/server/services/stt/sarvam.md)).
- Smallest.ai, ElevenLabs, Deepgram, Soniox, Speechmatics, Google, Azure, Anthropic, OpenAI and Ultravox are also supported.

**Turn detection**
- **Smart Turn v3** has been the default since 0.0.102. It is a local ONNX model that runs on CPU.
- **v3.2** covers 23 languages, **including Hindi and Marathi**. It has about 8M parameters, weighs 8 MB quantized, and takes about 65 ms on a Pipecat Cloud 1x instance ([overview](https://docs.pipecat.ai/api-reference/server/utilities/turn-detection/smart-turn-overview.md), [repo](https://github.com/pipecat-ai/smart-turn)).
- Krisp VIVA is also available.

**Pipecat Cloud** ([pricing](https://www.daily.co/pricing/pipecat-cloud/), no page date; [regions](https://docs.pipecat.ai/deployment/pipecat-cloud/guides/regions); [Exotel WebSocket](https://docs.pipecat.ai/deployment/pipecat-cloud/guides/telephony/exotel-websocket))
- Agent hosting:
  - agent-1x (0.5 vCPU, 1 GB): **$0.01/min active**, $0.0005/min reserved.
  - agent-2x: $0.02/min. agent-3x: $0.03/min.
- Telephony and extras:
  - WebSocket telephony has no Pipecat charge; your carrier bills you.
  - Daily PSTN costs $0.018/min and SIP $0.003–0.02/min. SIP REFER costs $0.20 per transfer.
  - Krisp VIVA is free up to 10k min/month, then $0.0015/min. Recording costs $0.005/min.
- Concurrency is "unlimited included".
- Regions: us-west (the default), us-east, eu-central and **ap-south (Mumbai)**.
- Managed WebSocket endpoints exist for Twilio, Telnyx, Plivo and **Exotel** (`wss://{region}.api.pipecat.daily.co/ws/exotel?serviceHost={agent}.{org}`, set up through Exotel's App Bazaar Voicebot applet).
- There is no documented tenant or sub-account concept (UNVERIFIED).

**Per-call config and tools**
- The session start request carries `"body": {...}`, which the bot reads as `args.body` ([docs](https://docs.pipecat.ai/pipecat-cloud/fundamentals/active-sessions.md)). You build the prompt, voice, STT language and tools per call from it, or load a per-tenant Flows config.
- Tools can be declared with `FunctionSchema` or as direct functions. MCP is supported, and Flows transitions between nodes are driven by function calls.

**Multi-tenancy:** none. Pipecat is a library, so tenancy, config storage, connectors, dashboards and billing are yours to build.

### 3.2 LiveKit Agents

**Maturity**
- Repo: https://github.com/livekit/agents. Apache-2.0, 14,361 stars.
- `livekit-agents` **1.8.3** was published to PyPI on 2026-09-23 ([PyPI](https://pypi.org/pypi/livekit-agents/json)). Earlier milestones: 1.0 on 2025-04-10, 1.8.0 on 2026-09-05.
- The Node SDK is `@livekit/agents` 1.9.1. The LiveKit server has 21,124 stars and `livekit/sip` has 472.
- Recent release notes:
  - 1.7.1 (Aug 27) added Sarvam realtime STT.
  - 1.8.0 added OpenTelemetry GenAI conventions, in-process PII redaction, Sarvam model support and a Vakyam TTS plugin.
  - 1.8.1 added `DuplexModel`.
  - 1.8.2 cut startup time by about 800 ms.
- Indic plugins: **sarvam, gnani, smallestai, vakyam**, upliftai ([releases](https://github.com/livekit/agents/releases)).

**Turn detection** ([docs](https://docs.livekit.io/agents/logic/turns/turn-detector.md))
- The audio turn detector **v1** runs on LiveKit Inference and is free on LiveKit Cloud. **v1-mini** runs locally on CPU and is free everywhere.
- It covers 14 languages; **Hindi is the only Indian one**.
- The old text `MultilingualModel` is deprecated and will be removed in v2.0.
- **Adaptive interruption handling** (barge-in versus backchannel) is Cloud-only ([docs](https://docs.livekit.io/agents/logic/turns/adaptive-interruption-handling.md)).

**Telephony**
- LiveKit SIP supports inbound and outbound trunks, dispatch rules, DTMF, cold transfer (SIP REFER), warm transfer, Krisp and SRTP.
- It is "tested with" Exotel, Plivo, Twilio, Telnyx, Wavix, Sinch and didlogic, but there is **no Exotel-specific guide** ([docs](https://docs.livekit.io/sip/)).
- LiveKit Phone Numbers are US-only.

**India region** ([endpoints](https://docs.livekit.io/deploy/admin/regions/endpoints/); the `.md` URL returns 404; the SIP list was last updated 2026-03-13 and region groups 2026-05-14)
- Agent deployment regions are us-east, eu-central and **ap-south (Mumbai)**.
- The SIP endpoint is `{sip_subdomain}.india.sip.livekit.cloud`.
- `destination_country: "in"` originates calls from Hyderabad or Mumbai.
- The realtime region-pinning group `india` covers Mumbai and South India.
- India static IPs: 143.223.88.0/21, 161.115.160.0/19, 153.57.128.0/18.
- It is UNVERIFIED which plan tier region pinning requires.

**Pricing** ([pricing](https://livekit.com/pricing); both plans are listed as "starting at")

| Plan | Monthly fee | Agent minutes included | Concurrent sessions | SIP after included minutes |
|---|---|---|---|---|
| Build | $0 | 1,000 | 5 | — |
| Ship | $50 | 5,000, then $0.01/min | 20 | $0.004/min |
| Scale | $500 | 50,000, then $0.01/min | up to 600 | $0.003/min |
| Enterprise | custom | custom | custom | custom |

SIP minutes are included up to the same totals as agent minutes. LiveKit Inference (unified STT/LLM/TTS) costs $0.0002–0.0676/min depending on the model.

**Self-hosting:** agents run on any orchestrator. The SIP service needs its own deployment. The v1 turn detector and adaptive interruption are Cloud-only, so use v1-mini when self-hosting ([docs](https://docs.livekit.io/deploy/custom/deployments.md)).

**Per-call config and tools**
- Dispatch metadata is read with `ctx.job.metadata` ([docs](https://docs.livekit.io/agents/server/agent-dispatch.md)). You set `Agent(instructions=...)` per session.
- The source confirms `update_instructions()`, `update_tools()`, `on_enter()` and `on_user_turn_completed()` exist ([source](https://raw.githubusercontent.com/livekit/agents/main/livekit-agents/livekit/agents/voice/agent.py)).
- **Handoffs:** a tool returns a new `Agent`, and `userdata` and `chat_ctx` carry over. There is also a `summarize_session()` helper ([docs](https://docs.livekit.io/agents/logic/agents-handoffs/)).
- Tools use `@function_tool`. It also supports async tools, MCP (Python only) and RPC to the frontend ([docs](https://docs.livekit.io/agents/build/tools/)).

**Multi-tenancy:** build it yourself. The no-code Agent Builder is Cloud-only.

### 3.3 Others

- **Bolna** (Indian): OSS core under MIT, 769 stars, PyPI 0.10.264 (2026-09-26), plus a hosted platform. The OSS README (possibly stale) still says Exotel is "coming soon", while the hosted docs support Exotel, Plivo, Vobiz and Twilio. The hosted side is covered in §4.
- **jambonz:** a self-hostable SIP, media and CPaaS layer; feature-server is MIT and at v0.9.8. Its `llm` verb supports speech-to-speech (S2S) vendors: OpenAI Realtime, Deepgram Voice Agent, Ultravox, ElevenLabs, Gemini Live and others. Tools go through a `toolHook` webhook. It is priced per concurrent session: Cloud $8/$6/$5 per session by tier; self-host $7 per session or $2,000/month unlimited per cluster ([pricing](https://www.jambonz.org/pricing), [llm verb](https://docs.jambonz.org/verbs/verbs/llm)). It is a telephony front-end, not an agent framework. Examples with Indian SIP trunks are UNVERIFIED.
- **TEN Framework (Agora):** 11,142 stars, 0.11.73 (2026-09-22). **Its licence is Apache 2.0 with added restrictions.** You may not deploy it "in a way that competes with Agora's offerings" (the TEN-Agent wording adds "and/or that allows others to compete"). You may deploy only "solely for your benefit and the benefit of your direct End Users". Hosting on end-user devices is forbidden. **This is a real legal risk for a resold multi-tenant SaaS; get legal review or avoid it** ([LICENSE](https://github.com/TEN-framework/ten-framework/blob/main/LICENSE)).
- **Dograh:** BSD-2, 5,743 stars. A self-hosted Vapi/Retell alternative **built on Pipecat**, with a visual workflow builder. It supports Twilio, Vonage, Telnyx, Plivo, **Vobiz**, Cloudonix and Asterisk, but not Exotel. Multi-tenant support is UNVERIFIED ([repo](https://github.com/dograh-hq/dograh)). It is worth reading as reference architecture.
- **Rapida:** Go/gRPC, 734 stars. Licensed **GPL-2.0 with conditions** (the logo must stay in the UI), or commercially. Indian telephony is UNVERIFIED.
- **Vocode:** last push 2024-11-15, last release 2024-06-17. **Dormant; do not use.**
- **OpenAI Agents SDK**, **Google ADK** and **Cartesia Line** are each tied to their own vendor's models. **Ultravox** (MIT, open-weights speech LLM) can be used as a Pipecat or LiveKit service.

### 3.4 Framework comparison

| | Pipecat | LiveKit Agents | Bolna | jambonz | TEN | Dograh |
|---|---|---|---|---|---|---|
| Licence | BSD-2 | Apache-2.0 | MIT core; proprietary hosted | MIT + commercial per-session licence | Apache-2.0 + anti-compete restrictions | BSD-2 |
| Latest | 1.12.0 (2026-09-26) | 1.8.3 (2026-09-23) | 0.10.264 | v0.9.8 tag | 0.11.73 | active |
| India hosting | Pipecat Cloud ap-south or self-host | LiveKit Cloud ap-south + India SIP | hosted (India) / on-prem | self-host | self-host | self-host |
| Turn detection | Smart Turn v3.2, local, Hindi + Marathi | v1 (Cloud) / v1-mini; Hindi only; adaptive interruption on Cloud | platform-managed | vendor S2S | TEN Turn Detection | Pipecat's |
| India telephony | Exotel (no auto hang-up), Plivo; community Acefone/AwaazAI | SIP: Exotel "tested", Plivo | Exotel, Plivo, Vobiz | any SIP (UNVERIFIED) | Twilio example only | Vobiz, Plivo |
| Indic speech | Sarvam STT/TTS/LLM, Smallest | Sarvam, Gnani, Smallest, Vakyam | Sarvam | via S2S vendors | limited | via Pipecat |
| Multi-tenant | build | build | enterprise sub-accounts | accounts (UNVERIFIED) | build (licence limits) | UNVERIFIED |

---

## 4. Managed platforms

### 4.1 Platform notes

**Vapi** ([pricing](https://vapi.ai/pricing), [events](https://docs.vapi.ai/server-url/events), [EU region](https://docs.vapi.ai/security-and-privacy/eu-region.md), [OpenAPI](https://api.vapi.ai/api-json))
- **Price:** a $0.05/min platform fee plus providers at cost.
  - Deepgram $0.0095–0.0099/min, OpenAI LLM $0.0077–0.0452/min, ElevenLabs TTS $0.0146–0.0238/min.
  - Plans: Core $29/month (10 concurrent lines); Pro 10% of the hosting fee with a $999/month minimum (30 lines, 10 orgs).
  - Add-ons: extra lines $10/month each, extra orgs $20/month each, HIPAA $2,000/month.
- **Per-call assistant selection:** `assistant-request` can return an `assistantId`, a transient assistant, a squad, a transfer `destination` (which overrides the rest) or an error. The **7.5 s end-to-end limit is fixed and cannot be configured**, because the carrier caps setup at 15 s. Vapi advises hosting near us-west-2 and aiming for under 6 s.
- **Regions:** US and EU only, one region per org.
- **India:** there is no Sarvam provider and no Exotel transport; grep counts on the OpenAPI are 0 for each. Exotel could only come in over BYO SIP and Sarvam through the custom-transcriber or custom-voice schemas. **Plivo lists Vapi as "Not supported" for Indian numbers** ([Plivo](https://plivo.com/docs/voice-agents/sip-trunking/deploy/calling-in-india)).
- **Workflows were retired on 2026-08-18** and stopped running on 2026-08-19. Vapi recommends migrating to Squads (members plus handoff tools) or to single assistants ([migration](https://docs.vapi.ai/workflows/legacy-migration.md)).
- **Campaigns:** up to 10,000 contacts with per-contact overrides. A pre-dial webhook can return only eligibility. Campaigns cannot be changed after creation and cannot be retried.
- **Tenancy:** orgs under one subscription, with pooled concurrency. The `/org` endpoints are not in the public paths, so creating orgs through the API is UNVERIFIED.

**Retell AI** ([pricing](https://www.retellai.com/pricing), [workspace](https://docs.retellai.com/accounts/workspace.md), [inbound webhook](https://docs.retellai.com/features/inbound-call-webhook), [billing exceptions](https://docs.retellai.com/accounts/billing-exceptions.md), [international](https://docs.retellai.com/deploy/international-call.md), [purchase number](https://docs.retellai.com/deploy/purchase-number.md))
- **Price:**
  - Infrastructure $0.055/min.
  - TTS $0.015/min, or $0.040/min for ElevenLabs voices.
  - LLM examples: Claude 5 Sonnet or GPT 5.6 Terra $0.064/min, Gemini 3.5 Flash $0.048/min, Claude 4.5 Haiku $0.025/min.
  - Custom SIP has no telephony charge. Batch calls cost $0.005 per dial. 20 concurrent calls are free, then $8/month per slot.
- **Billing gotchas:**
  - A prompt over 4,000 tokens scales billed duration by prompt tokens ÷ 4,000, rounded up. The count includes transcript, tools and knowledge-base content.
  - Calls under 10 s with a dynamic opening message are billed a 10 s minimum.
- **Numbers (corrected wording):** Retell sells **only US/CA numbers**, but calls from them are **not** limited to US destinations. Outbound calls reach about 15 countries, including **India at $0.15/min (Twilio) or $0.25/min (Telnyx)**. Retell cannot sell +91 numbers, so an Indian caller ID or inbound calls on an Indian number need custom telephony (elastic SIP trunk to `sip:sip.retellai.com`; PCMU, PCMA or G.722). The legacy LiveKit SIP endpoint is removed on 2026-09-30. Indian carriers and TRAI rules may block or flag calls into India from foreign caller IDs (not from Retell's docs).
- **Tenancy:** there is **no API to create, delete or switch workspaces**. Retell recommends one workspace, with tenants kept in your own DB and tracked through metadata and dynamic variables. Concurrency is per workspace (20 by default).
- **Per-call selection:** the inbound webhook can return `override_agent_id`, `override_agent_version`, `dynamic_variables`, `metadata`, `agent_override` or `reject`. Each attempt has a 10 s default timeout, with 3 attempts in total, then the number's default agent is used.
- **Hosting:** "We do not currently operate services within the European Union". In practice that means US hosting with no EU or India residency. Retell is still GDPR-compliant via a DPA and SCCs.
- **Strengths:** native CRM connectors (Salesforce, HubSpot, Dynamics, GoHighLevel, Zoho) with post-call write-back; weighted per-number agent lists; version tags.

**Bland AI** ([pricing](https://www.bland.ai/pricing), [SIP](https://docs.bland.ai/agents/sip.md))
- **Price:** Start $0.14/min (10 concurrent, 100 calls/day); Build $0.12/min plus $299/month (50 concurrent, 2,000 calls/day). LLM, STT and TTS are bundled.
- **Tenancy:** an Organizations API (create and delete orgs, members, billing, audit logs).
- **SIP:** TLS on port 5061 only, with an APAC edge at `asia2.sip.bland.ai`.
- **Languages:** `hi`, `hi-Latn` (Hindi in Latin script) and `babel` (beta).
- **Per-call:** `dynamic_data` fetches at call start and personas with `pathway_conditions`. Whether a webhook can switch persona is UNVERIFIED. BYO LLM is UNVERIFIED.

**ElevenLabs Agents / ElevenAgents** ([pricing](https://elevenlabs.io/pricing/agents), [Exotel](https://elevenlabs.io/docs/eleven-agents/phone-numbers/telephony/exotel), [personalization](https://elevenlabs.io/docs/eleven-agents/customization/personalization), [data residency](https://elevenlabs.io/docs/overview/administration/data-residency.md), [OpenAPI](https://api.elevenlabs.io/openapi.json))
- **Price:**
  - **$0.08/min on every plan.** Burst is $0.16/min and lets you run up to 3× your concurrency limit. Text messages cost $0.003 each.
  - **LLM usage is billed separately**, from ElevenLabs credits at the platform's per-model rates.
  - ElevenLabs charges no telephony fee; your carrier bills you directly.
  - Silent periods are billed at 5% of the rate. The ">10 s" threshold is UNVERIFIED.
  - Plan concurrency ranges from Free (4) to Business ($990/month, 12,375 min, 40 concurrent).
- **Native Exotel:**
  - An Exotel Voicebot applet opens a bidirectional WebSocket. Outbound calls go through Exotel's `Calls/connect.json`.
  - It works only on the Singapore (`api.exotel.com`) and Mumbai (`api.in.exotel.com`) clusters.
  - The India residency endpoint is `wss://api.in.residency.elevenlabs.io/v1/convai/conversation/exotel`.
  - The API includes `POST /v1/convai/exotel/outbound-call`. Batch calls can use Exotel by passing an Exotel-backed `agent_phone_number_id`; `phone_provider` appears only in the response, and the Exotel docs page does not mention batch calling.
- **Per-call:** the initiation webhook fires on inbound Twilio, Exotel, SIP trunk, WhatsApp and Twilio SMS calls. On outbound calls it fires only when no `conversation_initiation_client_data` was sent.
  - It returns `dynamic_variables` and `conversation_config_override` (prompt, **LLM**, first message, language, voice, ASR keywords), plus `branch_id` and `environment`.
  - It **cannot switch `agent_id`**. Its timeout is undocumented, and a failed webhook can stop the call from starting.
- **Languages:** Eleven v3 / v3 Conversational cover Hindi, Bengali, Gujarati, Kannada, Malayalam, Marathi, Punjabi, Tamil and Telugu. There is also a `hinglish_mode` flag on the agent.
- **LLMs:** Claude Haiku 4.5, Sonnet 5/4.6/4.5, Opus 4.8/4.7, GPT-5.x, Gemini 3.x, Qwen, and a custom LLM with cascading fallback.
- **Residency:** EU, **India** and Singapore are Enterprise options. Each is a separate workspace, and processing "may nevertheless occur outside" the region unless configured.
- **Batch calls:** Zero Retention Mode cannot be used with batch calls.
- **Tenancy:** workspaces and service accounts; no sub-tenant API.

**Synthflow** ([pricing](https://synthflow.ai/pricing), [subaccounts](https://docs.synthflow.ai/subaccounts), [Stripe overview](https://docs.synthflow.ai/stripe-overview), [config](https://docs.synthflow.ai/general-configuration)). Corrected wording:
- **White-label:** Synthflow offers agency features: subaccounts created through an API, agency branding and a custom domain. **In-product reselling through Stripe was removed on September 15, 2026**, so agencies must bill subaccounts through their own payment systems.
- **Price:** the pricing page lists only Enterprise, with contracts **starting at $30,000/year**.
- **LLMs:** **no Claude/Anthropic model can be selected.** The options are OpenAI GPT-4o, 4.1 and 5.x plus Synthflow's own LLMs. Claude appears only as an MCP client of Synthflow's MCP server.
- **Per-call:** the inbound webhook can return `override_model_id` (switches the agent) and `custom_variables`, within about 10 s with up to 3 retries, then `default_agent`.
- **India:** Hindi only; regions are Global, US and EU. Exotel is UNVERIFIED.
- **Versioning is UI-only.**

**OpenAI GPT-Live / Realtime SIP** ([pricing](https://developers.openai.com/api/docs/pricing), [SIP guide](https://developers.openai.com/api/docs/guides/realtime-sip.md), [data](https://developers.openai.com/api/docs/guides/your-data.md))
- **Price:** `gpt-live-1` costs $0.05/min billed per second, and backend model and tool usage is charged separately. `gpt-realtime-2.1` audio costs $32 in and $64 out per 1M tokens; the mini costs $10 and $20.
- **Inbound:** a webhook arrives, and you accept the call with a **full session config per call**.
- **Outbound SIP:** Live API only. It needs a trunk with **TLS + Opus + SDES-SRTP** and E.164 destinations. Whether Exotel supports this is UNVERIFIED.
- **Delegation:** "client delegation" lets any backend LLM do the reasoning.
- **India residency:** storage only, with no in-India processing.
- Hindi quality is UNVERIFIED. There are no campaigns and no tenant console.

**Twilio ConversationRelay:** $0.07/min plus Twilio voice and your LLM ([pricing](https://www.twilio.com/en-us/voice/pricing/in); [docs](https://www.twilio.com/docs/voice/conversationrelay), last modified 2026-08-24). **Not viable in India.** Twilio offers only +91800 toll-free numbers (the end-user address must be outside India), domestic calling is "N/A", and outbound calls to India can only come from international numbers ([guidelines](https://www.twilio.com/en-us/guidelines/in/voice)).

**Deepgram Voice Agent:**
- Price per minute, pay-as-you-go / Growth: Standard $0.075 / $0.068; BYO TTS $0.065 / $0.051; BYO LLM + TTS $0.050 / $0.041; Advanced $0.163 / $0.146.
- `claude-haiku-4-5` is Standard tier.
- **Aura TTS has no Hindi.** There is no native telephony and no India endpoint ([pricing](https://deepgram.com/pricing)).

**Gemini Live:** Gemini 3.8 Live costs $0.005/min audio in and $0.018/min audio out. Audio-only sessions are capped at **15 minutes**. The native formats are 16 kHz PCM in and 24 kHz out, and other input rates are resampled. It supports 99 languages including Hindi. There is no native telephony ([pricing](https://ai.google.dev/gemini-api/docs/pricing), [live guide](https://ai.google.dev/gemini-api/docs/live-guide)).

**Ultravox:**
- $0.05/min, SIP $0.005/min, billed in 6-second increments.
- A **native Exotel medium**, but credential import, HD audio, out-of-band DTMF and cold transfer are unsupported on Exotel.
- Languages: Hindi and Tamil only. It runs its own model with no BYO LLM for the main loop ([pricing](https://www.ultravox.ai/pricing), [telephony](https://docs.ultravox.ai/telephony/telephony-platforms.md)).

**Bolna, hosted** (India):
- **Pricing:** standard 6¢/min (₹5.52). Pilot: $500 for 12,000 min or $300 for 6,500 min, max 25 concurrent. 30-second pulses. BYOK supported ([pricing](https://www.bolna.ai/pricing)).
- **Telephony:** Exotel, Plivo, Vobiz and Twilio. Indian numbers cost $5/month ([numbers](https://www.bolna.ai/docs/buying-phone-numbers.md)).
- **Speech:** Sarvam STT and TTS.
- **Features:** a graph agent, `{{variables}}`, batch CSV, and post-call extraction pushed to your CRM.
- **Tenancy:** **enterprise sub-accounts "with full data isolation, unified billing"** ([docs](https://www.bolna.ai/docs/enterprise/sub-accounts.md)). On-prem is available through enterprise.
- **This is the closest India-native competitor or white-label candidate.**

**Sarvam Voice Agents:**
- A cascaded pipeline: Saaras v4 → open-weight models plus `sarvam-105b-conversations` (auto-routed) → Bulbul v3.
- Sarvam says its stack is "developed and operated entirely in India".
- Telephony: Exotel, Twilio, Smartflo, Vobiz and others. Features: call transfer, webhooks and 60-minute calls ([docs](https://docs.sarvam.ai/conversations/build/models.md), [changelog](https://docs.sarvam.ai/changelog)).
- **Whether it accepts a bring-your-own model is UNVERIFIED.** The homepage line "Bring your own model or use ours" sits under Work Agents, not Voice Agents. Pricing was not researched.

### 4.2 Managed-platform comparison

| Platform | All-in $/min for India (est.) | Tenancy / white-label | India carrier | Hindi / Indic | Claude? | Per-call selection at call start | Residency |
|---|---|---|---|---|---|---|---|
| Vapi | 0.088–0.134 + carrier | Orgs; no public org API | BYO SIP; Plivo says not supported for India | Deepgram multi; no Sarvam | Yes | **Native**: assistant-request; fixed 7.5 s | US, EU |
| Retell | 0.10–0.164 with BYO SIP | Workspaces; **no create API** | Custom SIP; sells US/CA numbers only (these can call India at $0.15/min) | hi-IN; ta, kn, mr partial | Yes | **Native**: override_agent_id; 10 s × 3 | US only |
| Bland | 0.12–0.14 bundled | Orgs API | Own SIP; APAC edge | hi, hi-Latn | UNVERIFIED | Partial | Enterprise residency / on-prem |
| ElevenLabs | ~0.091–0.105 incl. carrier | Workspaces | **Native Exotel** | v3: 9 Indic languages; `hinglish_mode` | Yes (Haiku 4.5, Sonnet 5) | **Override-only** (no agent switch) | **India** (Enterprise), EU, SG |
| Synthflow | UNVERIFIED ($30k/yr min) | Subaccounts API, branding, domain; **Stripe rebilling removed 2026-09-15** | SIP / Twilio | Hindi | **No** | **Native**: override_model_id | Global, US, EU |
| OpenAI GPT-Live SIP | 0.05 + backend LLM + carrier | DIY | Needs Opus/SRTP/TLS trunk | UNVERIFIED | Via client delegation | By design | India storage only |
| Twilio ConversationRelay | ~0.12–0.14 + LLM | DIY | **No Indian DIDs** | hi-IN | Yes (you host) | By design | UNVERIFIED |
| Deepgram Voice Agent | 0.05–0.075 + carrier | DIY | Bridge yourself | STT yes; **no Hindi TTS** | Yes | By design | EU; self-host |
| Gemini Live | ~0.023 + bridge | DIY | Bridge | 99 languages | No | By design | UNVERIFIED |
| Ultravox | 0.05 + 0.005 SIP + carrier | DIY | Native Exotel (limited features) | Hindi, Tamil | No | By design | UNVERIFIED |
| Bolna | 0.042–0.06 | **Sub-accounts with data isolation** | Exotel, Plivo, Vobiz | Sarvam | Custom LLM (OpenAI-compatible) | Variables / graph (dynamic selection UNVERIFIED) | India |

**Regulatory gap:** none of Vapi, Retell, Bland, ElevenLabs or Synthflow documents TRAI features such as DND scrubbing, DLT or caller-ID registration, number-series enforcement or A2P declaration. The new platform has to own all of them.

---

## 5. Indian telephony

### 5.1 Hard constraints (these drive vendor choice)

1. **Media anchoring.** Plivo's docs say: "TRAI regulations require voice traffic for India calls to be anchored on servers located in India". Your platform must terminate SIP and media on infrastructure in India. Calls that violate this fail outright; they do not degrade.
   - The hangup cause is **4590** on Plivo's Voice Agents SIP-trunking path and **2070** ("Violates Media Anchoring") in the Voice API reference.
   - "Both legs of a call must originate and terminate within India."
   - **So the bot, its WebSocket or SIP termination, and any LiveKit media must run in an Indian region** ([Plivo, calling in India](https://plivo.com/docs/voice-agents/sip-trunking/deploy/calling-in-india), [Plivo, India calling rules](https://plivo.com/docs/voice/concepts/india-calling), [hangup causes](https://www.plivo.com/docs/voice/troubleshooting/hangup-causes)).
   - Whether sending call audio to a foreign STT API (for example the Deepgram fallback) counts under anchoring, or only as DPDP cross-border processing, is UNVERIFIED.
2. **AI calls are A2P calls.** TCCCPR (Third Amendment) 2026 clause 2(ea) defines an A2P call as one "initiated by an application, software system, or automated platform without direct human dialling", including "pre-recorded/artificial voice technologies".
   - Under reg 4, the Sender declares A2P use and CLI ranges to its originating carrier (the OAP), and **the OAP records this on DLT**.
   - **Undeclared A2P calls are treated as UCC.**
   - This takes effect 60 days after Gazette publication ([regulation](https://www.trai.gov.in/sites/default/files/2026-09/Regulation_18092026.pdf), [PR 119/2026](https://www.trai.gov.in/sites/default/files/2026-09/PR_No119of2026.pdf), both 18-Sep-2026).
3. **Number series.**
   - **140xx:** promotional calls only.
   - **1600xx:** BFSI and Government service/transactional calls.
   - **1601xx (new):** non-BFSI service/transactional calls. Phase-I covers **utilities and logistics/courier only**. Numbers are issued only to eligible entities, never to intermediaries or aggregators, and never for promotional use ([TRAI Direction 10-Aug-2026](https://trai.gov.in/sites/default/files/2026-08/Direction_10082026.pdf)).
   - Landline-series DIDs (022, 080 and so on) are for "service and transactional calls only".
   - Plivo: "using the wrong series is itself a regulatory violation"; "cold calling is prohibited in India".
   - Sectors outside Phase-I place their service calls from declared 10-digit numbers.
4. **Twilio (and probably Telnyx and Vonage) cannot supply Indian DIDs.** Twilio offers only +91800 toll-free numbers, and the end-user address must be outside India. Telnyx lists no India number types. Vonage is UNVERIFIED.
5. **OSP / licensing (background, UNVERIFIED).** A non-licensed SaaS still buys PSTN access from a licensed operator or VNO. Plivo calls itself an "Access Service Provider (VNO)". The DoT pages could not be fetched.

### 5.2 Provider comparison

| Provider | Indian DID | Real-time media | Audio format | Per-tenant provisioning by API | Public INR price | Fit |
|---|---|---|---|---|---|---|
| **Plivo India** (Mumbai data region) | Landline, 140 and 160. KYC for 080/022 numbers is automated, usually about 5 min | WebSocket `<Stream>` (bidirectional, `keepCallAlive`) and Zentrunk SIP (LiveKit; ElevenLabs India deployment) | μ-law 8k, L16 8k or L16 16k | **Yes**: India-only Compliance API; Reseller type needs one application per customer; Buy Number takes `compliance_application_id`; subaccounts | **₹0.38/min in and out, ₹200/month per DID, streaming included**, 30-second pulse | **Primary** |
| **Exotel** | Landline, mobile, toll-free. KYC needed; dashboard limit of 5 numbers per day | AgentStream: Connect Voice AI API, Voicebot/Stream applets, ExoML `start_stream`. Also Dynamic SIP (LiveKit-tested) and StreamKit Cloud | **16-bit little-endian PCM** at 8k (default), 16k or 24k. **Not μ-law** | Partial: ExoPhones search and buy API. Per-tenant KYC and sub-accounts undocumented | **Not published** (sales quote) | **Secondary / failover**. Your team knows it, and 16k/24k audio helps STT |
| Tata Tele Smartflo | Yes (it is an operator) | Bidirectional WebSocket shaped like Twilio's | **μ-law 8k only** | No purchase API found | Not published | Option where a tenant brings its own Tata account |
| Ozonetel / Knowlarity / Airtel IQ | Likely | Bring-your-own-bot streaming UNVERIFIED | ? | UNVERIFIED | No | Skip for MVP. Ozonetel is more a competitor than a carrier |
| Twilio / Telnyx / Vonage | **No** | — | — | — | — | Not viable for domestic Indian calls |

### 5.3 Provider details

**Plivo** ([pricing](https://www.plivo.com/voice/pricing/in/), [SIP pricing](https://www.plivo.com/sip-trunking/pricing/in/), [rent India numbers](https://plivo.com/docs/numbers/rent-india-numbers), [Compliance API](https://plivo.com/docs/numbers/compliance), [subaccounts](https://plivo.com/docs/account/api/subaccount), [stream](https://plivo.com/docs/voice-agents/audio-streaming/xml/stream), [concurrency](https://plivo.com/docs/voice/concepts/india-concurrency), [UCC](https://plivo.com/docs/voice/concepts/ucc-management), [140 series](https://plivo.com/docs/voice/concepts/140-series-provisioning))
- **Pricing:**
  - ₹0.38/min in and out, 30-second pulse on both the Voice API and SIP trunking.
  - DID ₹200/month. Audio streaming included.
  - Browser SDK/WebRTC ₹0.25/min. Noise cancellation ₹0.12/min. Transcription ₹0.81/min. AMD ₹0.
  - Recording is free, with 90 days of free storage.
- **Eligibility:**
  - Only businesses registered in India can use it, and the caller ID must be a Plivo number.
  - The org must be created with **India as its data region, which cannot be changed later**. You can create a new org under the same login instead.
  - KYC takes one document (GST certificate, Certificate of Incorporation or Udyam).
- **Compliance applications:** Buy Number takes `compliance_application_id`. If you leave it out, Plivo attaches an accepted application automatically, or errors if the account has none.
- **Stream:**
  - `contentType` can be `audio/x-l16;rate=8000` (the default), `audio/x-l16;rate=16000` or `audio/x-mulaw;rate=8000`.
  - `extraHeaders` carries custom key-values. `streamTimeout` defaults to 86400 s.
  - Events: start, media (about 20 ms), playAudio, clearAudio and checkpoint. One stream per call.
- **Concurrency:**
  - The default is **50 concurrent PSTN calls** across inbound and outbound, the Voice API and SIP, and calls count while ringing.
  - CPS is the limit ÷ 25, so 2 by default.
  - **Hard enforcement since 2026-04-20:** calls over the limit fail instantly with 5030 (Voice API) or 5190 (Zentrunk). Raise the limit by support ticket.
- **UCC handling:** you must provide opt-in proof within 5 business days of a complaint. Unresolved complaints get the compliance application suspended.
- **140/160 provisioning:** needs Tata DLT registration of the principal entity (PE) and telemarketer (TM), a NOC for each number, and voice-header approval. Plivo accepts it only when the TM is registered in Mumbai or Karnataka and only through Tata DLT. A "Partner-Managed" setup, where the SaaS acts as TM, is supported.

**Exotel** ([Stream/Voicebot applet](https://support.exotel.com/support/solutions/articles/3000108630-working-with-the-stream-and-voicebot-applet), modified 16-Sep-2025; [AgentStream overview](https://developer.exotel.com/docs/agentstream/overview); [official Agent-Stream repo](https://github.com/exotel/Agent-Stream); [Dynamic SIP](https://developer.exotel.com/docs/sip-trunking/dynamic-sip-trunking); [make-a-call API](https://developer.exotel.com/api/make-a-call-api); [ExoPhones](https://developer.exotel.com/docs/exophones/overview); [KYC](https://support.exotel.com/support/solutions/articles/35760), modified 11-Sep-2025)
- **Audio:** base64 raw/slin, 16-bit little-endian mono PCM, at 8 kHz by default or 16/24 kHz (`?sample-rate=16000` on the stream URL).
  - Outgoing chunks must be multiples of 320 bytes, between 3,200 bytes (100 ms at 8k) and 100,000 bytes. Bad sizes cause 20 ms waits and audio gaps.
  - Events: connected, start, media, dtmf, stop, mark, clear.
  - **At most 3 custom parameters, with a combined length of 256 characters.** Pass a short call token and look up context server-side.
- **Connect Voice AI API:** `POST /v1/Accounts/{sid}/Calls/connect` with `From`, `CallerId`, `StreamUrl` (ws/wss, under about 600 characters) and `StreamType=bidirectional`. Optional: `Record`, `TimeLimit` (≤14,400 s), `CustomField` (≤128 characters) and `StatusCallback`.
  - The host is `api.in.exotel.com` (Mumbai) or `api.exotel.com` (Singapore), and the account needs Voicebot/Connect Voice AI enabled.
  - The Connect API details come from Exotel's official GitHub repo. The developer.exotel.com Connect pages returned 404 during the fact-check.
- **Limits:** classic call API rate limit 200 requests/min (429). Dynamic SIP (Mumbai and Singapore, TLS 5061) is also 200 requests/min.
- **Numbers:** the dashboard allows **5 ExoPhones per day per account** and needs a ₹500 balance. KYC approval time is undocumented.
- **Pricing:** voice streaming (AgentStream) is excluded from the published contact-centre pricing. **No per-minute price is published.**
- **Audio format note:** some integration notes describe the stream as "mulaw 8k". The current docs, the official repo (`AGENTSTREAM_WSS_PROTOCOL.md`: "16-bit linear PCM (not μ-law)") and Pipecat's serializer all say PCM. Verify the format before integrating.

**Tata Smartflo:** the bidirectional streaming doc (updatedAt 2025-10-10) fixes the codec at μ-law 8 kHz. There is click-to-call, hangup and dialler APIs, but no number-purchase API ([doc](https://docs.smartflo.tatatelebusiness.com/docs/bi-directional-audio-streaming-integration-document.md)).

### 5.4 Recommended telephony path

1. **Carrier interface.** Define `CarrierAdapter { buy_number, place_call, answer_url/stream_url, hangup, transfer, dtmf, status_callbacks }` with Plivo and Exotel implementations.
   - Normalise audio to the pipeline's rate at the edge.
   - Request **L16 16 kHz** from Plivo or Exotel wherever the playback path allows it, for better STT. Fall back to μ-law or L16 at 8k. Whether Plivo's playback supports L16 at 16k in both directions is UNVERIFIED; test it.
   - Implement explicit hangup for Exotel, because the Pipecat serializer does not do it.
2. **Plivo India org in the Mumbai data region.** For each tenant, run a Compliance API **Reseller** application with the tenant's own KYC documents, create a subaccount, and buy numbers with that tenant's `compliance_application_id`.
3. **Number series by purpose.**
   - Service and transactional calls (customer check-ins, a helpline) use landline-series DIDs.
   - Promotional calls need **140-series** numbers plus Tata DLT PE/TM registration and voice headers.
   - BFSI tenants need 1600, and utilities/logistics tenants move to 1601. Only the tenant can hold 1601 numbers.
4. **A2P declaration.** Before about **17-Nov-2026**, file the A2P declaration and the tenant's CLI ranges with the carrier (OAP) for every tenant. Block calls from any undeclared CLI.
5. **Host every media-terminating component in India.** Use Pipecat Cloud `ap-south`, or AWS/GCP Mumbai. If you use LiveKit, use its India region pinning.
6. **Capacity.** Plivo defaults to 50 concurrent calls and 2 CPS per account. Raise it by ticket, in steps of 25, before each tenant launch. Exotel's rate limit is 200 API requests/min.
7. **Inbound flow.** The carrier hits your answer URL. You look up the tenant from the number, prefetch the CRM, evaluate the RoutingPolicy, and return `<Stream>` or a stream URL containing a signed call token. The bot then loads the resolved config. You control this timing, unlike Vapi's fixed 7.5 s. Keep the CRM prefetch under about 2–3 s, and fall back to a default persona on timeout (this is a design guideline, not a vendor number).

---

## 6. Indian STT and TTS

### 6.1 STT (streaming, telephony, Hindi/Hinglish)

| Vendor / model | Indic coverage | 8 kHz / codec | Price (≈$/min) | Latency (vendor) | Notes |
|---|---|---|---|---|---|
| **Sarvam `saaras:v4`** (v3 is also on the WebSocket) | 23 codes (22 Indic + en-IN); `unknown` auto-detects; modes include **codemix** | `sample_rate=8000` is a connection parameter; **PCM only (wav, pcm_s16le, pcm_l16, pcm_raw), no μ-law**, so decode it first | **₹30/hr ≈ 0.0057** (batch with diarization ₹45/hr) | "<150 ms" first token (Fast mode) | Hosted in India. v4 reached the Realtime API on 2026-09-03. Keyterms (up to 50) on WebSocket since 2026-09-22. **Billed per connection, so streams do not auto-reconnect** (LiveKit docs). Saarika v2.5 has been legacy since 2026-06-29 |
| Deepgram Nova-3 `multi` / **Flux `flux-general-multi`** | Code-switching across 10 languages including **Hindi**. Nova-3 monolingual models for bn, gu, kn, mr, pa, ta, te (extraction was ambiguous; check it) | **μ-law and A-law accepted natively** | Nova-3 multi 0.0058 (promo; regular 0.0092); **Flux multi 0.0078** | UNVERIFIED | Flux has built-in turn detection and barge-in, plus `language_hint`. Hosting is probably US/EU (UNVERIFIED) |
| AssemblyAI Universal-3.5/3.6 Pro Realtime | 18 languages including Hindi; native code-switching | 8 kHz UNVERIFIED | $0.45/hr ≈ 0.0075, **billed on session time** | UNVERIFIED | Worth an A/B test for Hinglish |
| ElevenLabs Scribe v2 Realtime | Vendor tiers: Kannada and Malayalam ≤5% WER; Hindi, Bengali, Gujarati, Marathi, Tamil, Telugu and Odia 5–10%; Punjabi 10–20% | PCM 8–48k and μ-law | $0.39/hr ≈ 0.0065 | "~150 ms" | Code-switch support undocumented |
| Google Chirp 3 (STT V2) | **Only hi-IN is GA.** as, bn, gu, kn, ml, mr, or, pa, ta and te are Preview | 8 kHz guidance absent | $0.016 (first 500k min; tiers down to $0.004) | UNVERIFIED | **Only the `us` and `eu` multi-regions** ("more planned") |
| Azure Speech | hi, ta, te, bn, mr, gu, kn, ml, pa and en-IN; no Hindi-English code-switch locale | — | $1.00/hr ≈ 0.0167 (Central India) | UNVERIFIED | Has an India region |
| OpenAI `gpt-live-transcribe` | UNVERIFIED | UNVERIFIED | 0.017 | UNVERIFIED | |
| Gnani Prisma v2.5 | 10+ Indic languages | Trained on telephony audio | UNVERIFIED | "<200 ms P95" | Vendor claims #1 in 8 of 9 languages on Kathbath Noisy 8kHz and 96% code-switch accuracy. Benchmark it |
| Smallest Pulse | Streaming in 21 languages incl. Hindi; `multi-south-indic` code-switching (India region) | — | Bundled ~0.009 | — | Has an India endpoint |

Sources: [Sarvam STT WebSocket](https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe/ws), [Sarvam changelog](https://docs.sarvam.ai/api-reference-docs/changelog), [Saaras v3 blog](https://sarvam.ai/blogs/asr) (2026-02-10), [Saaras v4 blog](https://sarvam.ai/blogs/introducing-saaras-v4) (2026-08-24), [Sarvam pricing](https://www.sarvam.ai/api-pricing), [LiveKit Sarvam plugin](https://docs.livekit.io/agents/models/stt/sarvam/), [Deepgram languages](https://developers.deepgram.com/docs/models-languages-overview), [Deepgram Flux language prompting](https://developers.deepgram.com/docs/flux/language-prompting), [Deepgram pricing](https://deepgram.com/pricing), [AssemblyAI languages](https://www.assemblyai.com/docs/faq/language-support-for-real-time-transcription.md), [AssemblyAI pricing](https://www.assemblyai.com/pricing), [ElevenLabs STT](https://elevenlabs.io/docs/overview/capabilities/speech-to-text.md), [ElevenLabs API pricing](https://elevenlabs.io/pricing/api), [Chirp 3](https://docs.cloud.google.com/speech-to-text/docs/models/chirp-3) (updated 2026-09-24), [Google STT pricing](https://cloud.google.com/speech-to-text/pricing), [Azure prices API](https://prices.azure.com/api/retail/prices), [Gnani](https://www.gnani.ai/speech-to-text-api), [Smallest Pulse](https://docs.smallest.ai/waves/documentation/speech-to-text-pulse/overview).

**Vendor accuracy claims (none independently verified):**
- Saaras v3: about 19% WER on IndicVoices (top 10 languages), claimed to beat GPT-4o-transcribe, Gemini 3 Pro, Nova-3 and Scribe v2.
- Saaras v4: language-ID error 5.22% (22 languages) and 2.9% (top 10), and 16.03% WER with keyterms on IndicContextEval L5. It gives no 8 kHz or code-mix figures.
- The Artificial Analysis STT leaderboard uses English-only datasets.

### 6.2 TTS (streaming, Hindi/Hinglish, 8 kHz)

| Vendor / model | Indic | Telephony output | Price | Latency (vendor) | Notes |
|---|---|---|---|---|---|
| **Sarvam Bulbul v3** | 11 languages: bn, en, gu, hi, kn, ml, mr, od, pa, ta, te | **μ-law and A-law at 8000 Hz** (v3 defaults to 24 kHz; request 8 kHz explicitly) | **₹3 per 1k chars** (≈$0.034 per 1k; ≈$0.015 per call-min) | UNVERIFIED | Stable since 2026-02-01. **In a blind A/B study run by Josh Talks (20k+ votes, 500+ annotators; Sarvam published it and calls it independent), Bulbul v3 was the top performer at 8 kHz** against ElevenLabs v3 alpha, Flash v2.5 and Cartesia Sonic-3. ElevenLabs v3 alpha led at full band. Voice-cloning API since 2026-09-01 (13 target languages per the changelog, 12 per the models page; price UNVERIFIED) |
| ElevenLabs Flash / Turbo v2.5 | 32 languages incl. Hindi (Flash covers Hindi and Tamil among Indic) | `ulaw_8000`, `alaw_8000`, `pcm_8000` (support on the WebSocket is **inferred from the official SDK output-format enum**; the WebSocket doc page lists no values) | $0.05 per 1k chars | "~75 ms" | |
| ElevenLabs Eleven v3 Conversational | 70+ languages incl. 9 Indic | same | $0.05 per 1k | "~280 ms" | Warmer voice; A/B it for check-in calls |
| Cartesia Sonic 3.6 (`sonic-3.6-2026-08-27`) | 44 languages incl. hi, ta, te, bn, mr, gu, kn, ml, pa, plus Odia and Urdu; **"expanded support for Hindi transcripts written in Latin script"** | `pcm_mulaw` / `pcm_alaw` at 8 kHz | about $0.037–0.05 per 1k (derived from credits) | UNVERIFIED | #1 overall on the Artificial Analysis TTS arena (Elo 1277), which is not Hindi-specific |
| Smallest Lightning v3.1 | About 10 Indic languages; Hindi code-switching | μ-law | Bundled ~$0.09/min (per-character API price UNVERIFIED) | "~200 ms" | |
| Google Chirp 3 HD | hi, ta, te, bn, mr, gu, kn, ml, pa, en-IN | MULAW / ALAW streaming | $30 per 1M chars | UNVERIFIED | |
| Azure Neural | Indic voices exist | — | $15 per 1M (Neural), $22 (HD) | UNVERIFIED | Central India region |
| Rime Coda | 8 languages incl. Hindi | — | $0.05 per 1k | P50 96 ms | Hindi quality UNVERIFIED |
| Gnani Timbre v2.5 (beta) | 10 Indic languages | WebSocket PCM | UNVERIFIED | "<250 ms p95" | Vendor claims MOS 4.23 at 8 kHz |
| Deepgram | **No Indic TTS** (Aura-2 covers en, es, de, fr, nl, it, ja). The languages of the new Flux TTS ($0.045 per 1k) are undocumented | | | | |

Sources: [Sarvam TTS stream](https://docs.sarvam.ai/api-reference-docs/text-to-speech/stream), [Bulbul v3 blog](https://sarvam.ai/blogs/bulbul-v3) (2026-02-05), [ElevenLabs models](https://elevenlabs.io/docs/overview/models), [ElevenLabs SDK output-format enum](https://raw.githubusercontent.com/elevenlabs/elevenlabs-python/main/src/elevenlabs/types/text_to_speech_output_format_enum.py), [Cartesia models](https://docs.cartesia.ai/build-with-cartesia/tts-models/latest), [Cartesia pricing](https://cartesia.ai/pricing), [Artificial Analysis TTS leaderboard](https://artificialanalysis.ai/text-to-speech/leaderboard), [Smallest Lightning](https://docs.smallest.ai/waves/documentation/text-to-speech-lightning/overview), [Chirp 3 HD](https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd), [Google TTS pricing](https://cloud.google.com/text-to-speech/pricing), [Rime pricing](https://www.rime.ai/pricing), [Gnani TTS](https://www.gnani.ai/text-to-speech-api), [Deepgram TTS models](https://developers.deepgram.com/docs/tts-models).

### 6.3 Recommended default and fallback

- **STT default: Sarvam `saaras:v4` over WebSocket.**
  - Settings: `sample_rate` 16000 if the carrier sends 16k, otherwise 8000; `language_code=hi-IN` or `unknown`; `mode=codemix`; `vad_signals` and `flush_signal`; up to 50 keyterms per tenant (names, drug names, places).
  - Pin `saaras:v3` as a rollback.
  - Handle per-connection billing and no auto-reconnect: reconnect yourself on errors, and expect a new billed connection each time.
- **STT fallback: Deepgram `flux-general-multi` with hints hi and en.** It takes native μ-law, has built-in turn detection, and costs $0.0078/min. Also:
  - Benchmark Gnani Prisma on noisy 8 kHz audio.
  - A/B AssemblyAI U3.6 Pro Realtime on Hinglish.
- **TTS default: Sarvam Bulbul v3, μ-law or L16 at 8 kHz** (16 kHz if the carrier plays it). Clone a voice per tenant persona.
- **TTS fallback: ElevenLabs Flash v2.5 (`ulaw_8000`).** A/B Eleven v3 Conversational for warmth, and Cartesia Sonic 3.6 for Romanized Hindi.
- **Architecture:** STT and TTS sit behind a provider interface, configured per tenant, persona and language. Fail over automatically on WebSocket errors, and switch providers mid-call only at turn boundaries.
- **Eval (do this before launch):** record real 8 kHz calls from the target use case in Hindi, Hinglish and one regional language (for example Marathi, Tamil or Bengali). For STT, measure WER and entity accuracy (names, phone numbers, dates, medicines). For TTS, run MOS preference tests on the phone line. **No independent Hinglish or 8 kHz benchmark exists.**
- **Billing caveat:** check how each vendor counts Devanagari characters (UNVERIFIED).

---

## 7. LLMs for voice

### 7.1 Candidates

| Model | $ per M tokens, in / out (cached in) | Latency signal | Voice-relevant notes | Source |
|---|---|---|---|---|
| **Claude Haiku 4.5** (`claude-haiku-4-5-20251001`) | 1 / 5 (0.10) | Measured TTFT **0.70 s**, about 81 tok/s | **Minimum cacheable prompt is 4,096 tokens**, so short voice prompts may silently not cache. Retirement "not sooner than 2026-10-15" and no successor is listed; with no 60-day notice posted, the **earliest retirement is about late Nov 2026**. Rejects `inference_geo`. Tool-use system prompt overhead is 496 tokens | [pricing](https://platform.claude.com/docs/en/about-claude/pricing), [deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations), [caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching), [Artificial Analysis](https://artificialanalysis.ai/models/claude-4-5-haiku) |
| **Claude Sonnet 5** (`claude-sonnet-5`, released 2026-06-30) | **2 / 10** (0.20). The introductory price is now standard; the planned rise to $3/$15 was cancelled | "Fast" (label). **No reliable TTFT figure at low effort**; Artificial Analysis numbers are at max effort and useless for voice | 1,024-token cache minimum, 1M context. Adaptive thinking, default effort `high`; use **low effort** for voice. `thinking: disabled` is accepted, but Anthropic's guidance for Opus 5 says that with thinking off the model sometimes writes tool calls as visible text, so A/B it. Supported until at least 2027-06-30. **About 30% more tokens** for the same text | same, plus [effort](https://platform.claude.com/docs/en/build-with-claude/effort) |
| Claude Opus 5.5 / Fable 5.1 | 4/20; 10/50 | "Moderate" / "Slower" | Thinking cannot be disabled; forced `tool_choice` returns 400. Not for real-time voice | same |
| **GPT-6 Luna** | 0.10 / 0.50 (0.01) | UNVERIFIED (non-reasoning) | **On Chat Completions, GPT-6 Luna and Sol support function calling only with `reasoning_effort=none`.** Use the Responses API for tools at other effort levels. (The function-calling guide says GPT-6 Astra needs the Responses API for tools, and the Astra model page conflicts with that.) Knowledge cutoff 2026-05-18 | [pricing](https://developers.openai.com/api/docs/pricing), [model page](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| GPT-6 Sol | 2 / 10 (0.20) | UNVERIFIED | Same tool rule as Luna | [model page](https://developers.openai.com/api/docs/models/gpt-6-sol) |
| gpt-5.4-mini / nano | 0.75 / 4.50; 0.20 / 1.25 | — | More proven fallback | pricing |
| Gemini 3.8 Flash / 3.5 Flash-Lite | 0.75 / 3.75 (rises to 1.50 / 7.50 after 2026-12-31); 0.30 / 2.50 | Flash thinking **cannot be disabled** (low, medium or high only) | Flash-Lite is "low-latency" | [pricing](https://ai.google.dev/gemini-api/docs/pricing) (updated 2026-09-24), [thinking](https://ai.google.dev/gemini-api/docs/thinking) |
| Groq gpt-oss-120b / Cerebras gpt-oss-120b | 0.15 / 0.60; 0.35 / 0.75 | about 500 / about 3,000 tok/s | Cerebras warns the model "may invoke tools not explicitly provided" | [Groq models](https://console.groq.com/docs/models), [Cerebras](https://inference-docs.cerebras.ai/models/openai-oss) |
| **`sarvam-105b-conversations`** | ₹29.28 / ₹73.20 (₹10.98 cached) | UNVERIFIED | **32K context** (base `sarvam-105b` has 128K). Post-trained for voice agents; handles native-script, romanized and code-mixed input in 10 Indic languages plus English. OpenAI-compatible tools. Reasoning is on by default at low; set `reasoning_effort=None` to turn it off. `parallel_tool_calls:false` is not enforced. **Sarvam-M is deprecated.** Self-reported Tau2 average 68.3 | [model page](https://docs.sarvam.ai/api/getting-started/models/sarvam-105b), [pricing](https://www.sarvam.ai/api-pricing), [blog](https://www.sarvam.ai/blogs/sarvam-30b-105b) (2026-03-06) |

**Data residency:**
- Claude's `inference_geo` accepts only `us` (1.1×) or `global`.
- On Bedrock, Mumbai and Hyderabad offer only the Global cross-Region profile for Claude, and the geo profiles are us, eu, au and jp.
- **So there is no guaranteed in-India Claude inference** ([data residency](https://platform.claude.com/docs/en/manage-claude/data-residency), [Bedrock model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-opus-5-5.html)).
- OpenAI's India region stores data in India but does not process it there.
- Vertex AI regions in India are UNVERIFIED.

**Hindi (Anthropic's figures, professionally translated MMLU relative to English):** Sonnet 4.5 96.7%, Haiku 4.5 92.4%. No figures are published for Sonnet 5 ([multilingual](https://platform.claude.com/docs/en/build-with-claude/multilingual-support)).

**Rough LLM cost per call-minute** (my arithmetic, 5 turns per minute): Haiku 4.5 about $0.006 cached, about $0.02 uncached; Sonnet 5 about $0.012–0.015; GPT-6 Luna under $0.001.

### 7.2 Cascaded vs speech-to-speech (S2S)

**τ2-bench voice** (English; airline / retail / telecom; pass^1; standard user simulator; [submissions](https://github.com/sierra-research/tau2-bench/tree/main/web/leaderboard/public/submissions), [taubench.com](https://taubench.com/)):

| System | Date | Airline | Retail | Telecom |
|---|---|---|---|---|
| GPT-Live 1 (`gpt-live-1-diamond-alpha` front end, **gpt-6-astra backend at medium reasoning**; names from submission notes, possibly internal) | 2026-09-09 | 82 | 79 | 84 |
| pine-voice-preview | 2026-08 | 70 | 70.2 | 86.0 |
| gpt-realtime-2 (xhigh) | 2026-06-24 | 58 | 47 | 22 |
| Gemini 3.1 Flash Live (thinking high) | 2026-04-02 | 64 | 46 | 22 |
| LiveKit cascaded (Nova-3 + **gpt-4.1** + Aura) | 2026-04 | 48 | 28.9 | 16.7 |

The LiveKit cascaded row uses an old LLM, so it is not a fair cascaded-vs-S2S comparison.

**Text baseline:** GPT-5.2 at reasoning `high` scores 83 / 81.6 / 89.7. At `none` it falls to **52.5 / 75 / 57.2** (GPT-5.2 user simulator, 4 trials). **Turning reasoning off costs a lot of tool accuracy.**

Sierra's τ-voice write-up (2026-05-01) says voice agents keep about 79% of their text capability. The main failures are misheard names, numbers and entities, and tool errors caused by bad transcription. **There is no Hindi or Indic track** ([blog](https://sierra.ai/blog/tau-voice-benchmarking-real-time-voice-agents-on-real-world-tasks)).

**Structural costs of S2S** ([LiveKit realtime docs](https://docs.livekit.io/agents/models/realtime/), plus the Gemini and OpenAI docs):
- It cannot `say()` a fixed script, which you need for compliance disclosures.
- User transcripts arrive late.
- You need a separate STT for turn detection.
- History can be loaded only as text.
- Gemini Live caps audio sessions at 15 minutes and needs transcoding (16k in, 24k out).
- No S2S vendor documents Hinglish quality or tool use in Hindi.

**Verdict: cascaded.** Reasons:
- Indic-specialised STT and TTS.
- Deterministic tool calling on a text LLM.
- Text transcripts for CRM write-back and audit.
- Exact disclosure scripts.
- The LLM can be swapped per tenant.

Keep S2S as a later experiment in a "front end plus your backend" form: GPT-Live client delegation, or Gemini Live in half-cascade.

### 7.3 LLM recommendation
- **Default now: Claude Haiku 4.5.**
  - Make sure the cached prefix (system prompt, tool schemas and static tenant context) is **at least 4,096 tokens**, or accept uncached cost and latency.
  - Stream the output and keep turns short.
- **Planned default: Claude Sonnet 5 at low effort.**
  - A/B `thinking: disabled` against adaptive low effort on tool-call correctness.
  - First measure p50 and p95 TTFT from an India-region server.
  - Migrate before any Haiku 4.5 deprecation notice takes effect.
- **Cross-provider fallback (outages and latency hedge):** GPT-6 Luna through the **Responses API** at low reasoning, not `none`. The more proven alternative is gpt-5.4-mini.
- **India-processing option:** `sarvam-105b-conversations` for tenants that require in-India processing, gated on the in-house Hinglish tool-calling eval.
- **Eval (must do):** about 100 Hindi and Hinglish scripts with the tenant's CRM tools. Measure task success, tool-argument accuracy (names, phone numbers, dates) and p95 end-to-end latency on 8 kHz audio.

---

## 8. Canonical multi-tenant domain model

This model comes from the resource models of Vapi (public OpenAPI, 997 schemas), Retell (spec revision 2026-09-14-b240eb0), ElevenLabs (OpenAPI), Bland and Synthflow (docs), with India compliance entities added. **[D]** marks a point where the platforms diverge, followed by the choice recommended here.

### 8.1 Design principles
1. **Tenant provisioning is an API from day one.** Retell has no workspace API, and that is the main complaint against it for SaaS use. Quotas live at two levels: a pooled platform cap and a per-tenant cap. Vapi does this with Subscription plus Org; Synthflow with an agency pool plus subaccount limits.
2. **Keep the Persona separate from the Playbook (role).** Every platform bakes persona into the agent. This product needs to pick **who speaks** (persona: voice, personality, languages) independently of **what the call is for** (playbook: goal, script, tools, extraction). A RoutingPolicy composes the two per call.
3. **Configuration objects are versioned and immutable once published**, with deployment tags. This follows Vapi's vN and `configHash`, Retell's prod/staging tags with their own variables, and ElevenLabs' percentage traffic splits.
4. **Model multi-agent as members plus handoffs, not a node graph.** Vapi retired graph Workflows on 2026-08-18 in favour of Squads; Retell uses `agent_swap` and ElevenLabs `transfer_to_agent`. An optional per-playbook flow graph (Pipecat Flows) can still sit inside one agent.
5. **Compliance state is data, not policy text.** Consent records, A2P declarations, the number series and scrub results are first-class, and every call snapshots them.

### 8.2 Entities

**A. Tenancy, access and billing**
- **Tenant** {id, name, legal_entity_name, kyc_refs (GSTIN / CIN / Udyam), sector (bfsi | utilities | logistics | govt | other; this decides number-series eligibility), parent_tenant_id (nullable, for reseller nesting), status (active | suspended | frozen), data_residency (e.g. `in-mumbai`), plan_id, limits {concurrency, reserved_inbound_concurrency, outbound_daily, cps, billing_limit}, burst_enabled, default_timezone (Asia/Kolkata), default_locale, dlt_principal_entity_id, telemarketer_mode (tenant_is_tm | platform_as_tm), pii_policy (everything | except_pii | basic_only), recording_policy, retention_policy_id, default_webhook_endpoint_id, created_at}
- **User** {id, email, name} ↔ **Membership** {tenant_id, user_id, role: admin | developer | analyst | viewer}
- **ApiKey** {id, tenant_id, key_hash, scopes[] (resource × read/write), created_by, last_used_at, revoked_at}
- **Plan / Subscription** {id, included_minutes, included_concurrency, purchased_concurrency, per_min_rates{}, overage_policy, add_ons[]}
- **UsageRecord** {id, tenant_id, call_id, component (carrier | a2p_charge | stt | llm | tts | agent_hosting | analysis | kb | burst), quantity, unit (sec | tokens | chars), unit_price, cost, currency, provider}. This is the ledger behind `Call.cost_breakdown`, like Vapi's costBreakdown or Retell's product_costs.
- **Credential** {id, tenant_id (nullable for platform-owned), provider (anthropic | openai | sarvam | deepgram | elevenlabs | cartesia | plivo | exotel | sip_trunk | s3 | crm_*), auth_type (api_key | oauth2 | basic | hmac | bearer), secret_ref (KMS), scopes, status, last_verified_at}. BYO keys mean the platform stops charging for that component (Vapi's model).
- **AuditLog** {id, tenant_id, actor (user | api_key | system), action, resource_type, resource_id, before_hash, after_hash, ts, ip}

**B. Configuration (versioned)**
- **Persona** → **PersonaVersion** {persona_id, version_no, status (draft | published | archived), config_hash, display_name (the name the agent introduces itself with), personality_prompt, speaking_style {formality, pace, empathy}, languages[] (locale array), code_switch_mode (none | hinglish | auto), voice_by_language {locale: {tts_provider, voice_id, speed, pronunciation_dict_id}}, fallback_voices[], disclosure_line_template (per locale)}
- **Playbook** (role / agent) {id, tenant_id, name, purpose_category (**promotional | service | transactional | government**; drives compliance), description, current_published_version_id, tags[]}
- **PlaybookVersion** {playbook_id, version_no ("vN"), status, config_hash, parent_version_id, restored_from_version_id, created_by, created_at, and a config snapshot:
  - system_prompt_template, optional flow_graph (Pipecat Flows JSON: nodes, functions, transitions)
  - first_message_template, first_message_mode (agent_first | model_generated | wait_for_user)
  - llm {provider, model, effort / temperature, fallback_models[]}
  - stt {provider, model, mode (e.g. codemix), keyterms[], endpointing}, turn_taking {responsiveness, interruption_sensitivity, backchannel}
  - tool_bindings[] {tool_id, tool_version or `latest`}, kb_bindings[] {kb_id, top_k, threshold}, analysis_spec_ids[], crm_mapping_id
  - variable_schema[] {name, type, required, default, source (crm | request | system | collected), is_secret}
  - voicemail_policy, ivr_policy, max_duration_s, silence_timeout_s, end_call_rules
  - required_consent_types[], allowed_number_series[], calling_window_override
  - handoff_targets[] {playbook_id, condition_description, context_policy (full | summary | last_n)}}
- **DeploymentTag** {id, playbook_id, name (prod | staging | …), version_id, variable_overrides{}, traffic_split[] {version_id, weight} (optional A/B)}
- **RoutingPolicy** (the product's core; see 8.4) {id, tenant_id, name, applies_to (phone_number | campaign | api), crm_fetch {integration_id, lookup (by e164 / external_id), fields[], timeout_ms}, rules[] {priority, condition (expression over contact.*, call.*, time.*), playbook_tag_id, persona_version_id, overrides {language, first_message, prompt_fragment}}, default_target {playbook_tag_id, persona_version_id}, on_crm_timeout (use_default | reject | transfer), version fields}
- **Tool** → **ToolVersion** {tool_id, tenant_id, name, description, type (http | crm_action | transfer | end_call | dtmf | sms | kb_query | handoff | mcp | code), parameters_json_schema, http {url, method, headers, query, body_template, credential_id}, timeout_ms, retry {max, backoff}, async, speak_during (static | prompt), speak_after, response_variable_map {var: jsonpath}, error_mode}. Transfer sub-config {destination (number | sip | playbook | dynamic), mode (blind | warm_message | warm_summary), sip_verb (refer | dial), fallback}.
- **KnowledgeBase** {id, tenant_id, name} → **KBSource** {kb_id, type (file | url | text), status (processing | ready | failed), chunk_count, refresh_policy}
- **AnalysisSpec** {id, tenant_id, name, kind (extraction | disposition | success_eval | summary | scorecard), json_schema or enum_values, prompt, model, conditions[], pii_flag}. This mirrors Vapi's StructuredOutput, Retell's post_call_analysis_data and ElevenLabs' data_collection.

**C. Integrations and CRM**
- **Integration** {id, tenant_id, provider (salesforce | hubspot | zoho | leadsquared | custom_rest | …), credential_id, base_url, status, last_tested_at}
- **CrmMapping** {id, tenant_id, integration_id, match_key (e164 by default), prefetch_fields[] (data minimisation), inbound_field_map[] (CRM → Contact), analysis_to_field_map[] {analysis_spec_key, crm_field, update_mode (overwrite | fill_if_empty | merge)}, log_activity (bool), create_missing_records (bool), sync_schedule}. This is Retell's CRM config generalised.

**D. Telephony and numbering**
- **CarrierConnection** {id, tenant_id (or platform), provider (plivo | exotel | smartflo | sip_trunk), credential_id, api_host / region (e.g. `api.in.exotel.com`, Plivo India data region), subaccount_ref, termination_uri, codecs[], preferred_audio (l16_16k | l16_8k | mulaw_8k), cps_limit, concurrency_limit}
- **PhoneNumber** {id, tenant_id, e164, connection_id, **series (landline_10d | mobile_10d | tollfree | 140 | 1600 | 1601)**, kyc_application_id (Plivo `compliance_application_id`), a2p_declaration_id, allowed_purposes[], capabilities (voice_in, voice_out, sms, whatsapp), inbound_routing_policy_id, outbound_default_policy_id, fallback_number (used when concurrency is exhausted), business_hours, status}
  - **[D]** Vapi binds one assistant per number; Retell binds weighted lists by version or tag. **Bind a RoutingPolicy**, which is more general than either.
- **A2PDeclaration** {id, tenant_id, oap (carrier), cli_ranges[], purpose_categories[], declared_at, dlt_record_ref, status (draft | filed | recorded | rejected)}

**E. Callees and consent**
- **Contact** {id, tenant_id, e164 (unique per tenant), external_crm_id, integration_id, name, contact_type (customer | job_candidate | family_member | …), preferred_language, timezone, attributes{} (tenant custom fields), guardian_contact_id, vulnerability_flags {guardian_managed, minor}, last_synced_at}
- **ConsentRecord** {id, tenant_id, contact_id, **regime (trai | dpdp)**, type (explicit | inferred_existing_relationship | enquiry_7d | application_3m | service_ongoing_7d | legacy_registered), purpose, channel (voice | sms | whatsapp), evidence {artifact_type (form | recording | ivr_dtmf | email), artifact_ref, captured_at, captured_by}, valid_from, valid_until, revoked_at, revocation_channel, crf_registration_ref}
- **DncEntry** {id, scope (tenant | platform), tenant_id, e164, reason, source (in_call_intent | complaint | manual | crm), created_at}
- **ContactMemory** {contact_id, scope (playbook | persona), summary, facts{}, updated_at}. Bland and Synthflow have this concept. Use it for continuity across repeat check-in calls.

**F. Runtime**
- **Call** {
  - identity: id, tenant_id, direction (inbound | outbound | web), channel (pstn | sip | web), status (scheduled → queued → ringing → in_progress → forwarding → ended | failed | not_connected), carrier_call_id
  - refs: phone_number_id, from, to, contact_id, campaign_id, campaign_contact_id, routing_policy_version_id
  - **persona_selection** {rule_id, persona_version_id, playbook_version_id, deployment_tag, inputs_digest, crm_fetch_ms, fallback_used}, frozen at call start like Retell's agent_tag
  - active_agent_history[] (handoffs)
  - context: variables_in{}, variables_collected{}, overrides_applied{}, metadata{} (tenant-defined, e.g. crm_record_id)
  - **compliance_snapshot** {purpose_category, cli, series, a2p_declaration_id, consent_record_id, dnd_scrub_result, window_check, disclosures_played[] (with version), recording_consent, notice_link_sent}
  - timing: created_at, started_at, answered_at, ended_at, duration_ms, billable_seconds (after pulse rounding), queue_wait_ms
  - outcome: ended_reason {category (customer_hangup | agent_hangup | transfer | voicemail | ivr | no_answer | busy | failed | max_duration | silence | concurrency_limit | anchoring_violation | error), code (the carrier's code, e.g. Plivo 4590/5030)}, ended_by, transfer {destination, mode, status}
  - artifacts: transcript, messages[] {role, text, start_ms, end_ms, language}, recording {url, stereo_url, scrubbed_url, expires_at}, log_url
  - analysis: {summary, success, sentiment, disposition, extracted {spec_id: value}}
  - latency {e2e_p50, e2e_p95, stt, llm_ttft, tts_ttfb}, cost_breakdown{}, data_policy_applied
  - crm_writeback {status, attempts, last_error}
  - }
- **CallEvent** (append-only) {call_id, seq, ts, type (status_change | transcript_partial | transcript_final | tool_call | tool_result | handoff | transfer | language_change | interruption | disclosure_played | consent_captured | opt_out | error), payload}
- **ToolInvocation** {call_id, tool_version_id, args (redacted per policy), result, latency_ms, status, retries}
- **Campaign** {id, tenant_id, name, routing_policy_id, purpose_category, number_pool[] or dial_plan, schedule {start_at, end_at, timezone, call_windows[] {days[], start_min, end_min}}, max_concurrency, pacing {max_cps, max_calls_per_cli_per_hour}, retry_policy {max_attempts, backoff, retry_on [no_answer, busy, voicemail]}, voicemail_policy, consent_requirement, dnd_scrub_required, predial_hook_endpoint_id, status (draft | scheduled | in_progress | paused | completed | cancelled | archived), counters{}}
  - **[D]** Vapi campaigns cannot be changed after creation and cannot be retried; ElevenLabs and Synthflow can pause and resume, and ElevenLabs can retry. **Make campaigns editable while paused and give them an explicit retry_policy.** Recruiting campaigns need this.
- **CampaignContact** {campaign_id, contact_id, e164, variables{}, overrides{}, status (pending | skipped_consent | skipped_dnd | skipped_window | dispatched | in_progress | completed | failed | voicemail | cancelled), attempts[] → call_ids, outcome}

**G. Eventing**
- **WebhookEndpoint** {id, tenant_id, url (can be templated), headers, auth (hmac_secret | oauth2 | bearer), timeout_ms, retry_policy, subscribed_events[], status (active | auto_disabled after N consecutive failures, as ElevenLabs does after 10), scope (tenant | phone_number | playbook)}. Precedence: playbook > phone number > tenant, following Vapi's assistant > phoneNumber > org.
- **WebhookDelivery** {endpoint_id, event_id, attempt, status_code, latency_ms, next_retry_at}
- Signing: HMAC-SHA256 over the raw body plus a timestamp header, which is what every platform does.

**H. Compliance operations**
- **ComplaintCase** {id, tenant_id, cli, kind (ucc_complaint | ai_flag | oap_notice | opt_in_proof_request), received_at, **due_at** (5 business days for an OAP notice), status, evidence_refs[], resolution}
- **DataSubjectRequest** {id, tenant_id, contact_id, type (access | correction | erasure | nomination | withdraw_consent | grievance), received_at, due_at (≤90 days), status}
- **RetentionPolicy** {tenant_id, data_class (audio | transcript | extracted | cdr | logs), retain_days (min 365 for logs and traffic data), erase_on_withdrawal}; **ErasureJob** {policy_id, scope, sub_processors_notified[], certificate_ref}
- **SubProcessor** {name, purpose, region, data_classes[], dpa_ref}. This is the cross-border register.

### 8.3 Relationships

```mermaid
erDiagram
  TENANT ||--o{ MEMBERSHIP : has
  USER ||--o{ MEMBERSHIP : has
  TENANT ||--o{ API_KEY : issues
  TENANT ||--o{ CREDENTIAL : stores
  TENANT ||--o{ INTEGRATION : connects
  INTEGRATION ||--o{ CRM_MAPPING : uses
  TENANT ||--o{ PERSONA : defines
  PERSONA ||--o{ PERSONA_VERSION : versions
  TENANT ||--o{ PLAYBOOK : defines
  PLAYBOOK ||--o{ PLAYBOOK_VERSION : versions
  PLAYBOOK ||--o{ DEPLOYMENT_TAG : tags
  DEPLOYMENT_TAG }o--|| PLAYBOOK_VERSION : points_to
  PLAYBOOK_VERSION }o--o{ TOOL_VERSION : binds
  TOOL ||--o{ TOOL_VERSION : versions
  PLAYBOOK_VERSION }o--o{ ANALYSIS_SPEC : extracts
  PLAYBOOK_VERSION }o--o{ KNOWLEDGE_BASE : retrieves
  PLAYBOOK_VERSION }o--o| CRM_MAPPING : writes_back_via
  TENANT ||--o{ ROUTING_POLICY : defines
  ROUTING_POLICY }o--o{ PERSONA_VERSION : selects
  ROUTING_POLICY }o--o{ DEPLOYMENT_TAG : targets
  TENANT ||--o{ CARRIER_CONNECTION : uses
  CARRIER_CONNECTION ||--o{ PHONE_NUMBER : provides
  A2P_DECLARATION ||--o{ PHONE_NUMBER : covers
  PHONE_NUMBER }o--o| ROUTING_POLICY : inbound_routes_with
  TENANT ||--o{ CONTACT : owns
  CONTACT ||--o{ CONSENT_RECORD : has
  CONTACT ||--o{ CONTACT_MEMORY : has
  TENANT ||--o{ CAMPAIGN : runs
  CAMPAIGN }o--|| ROUTING_POLICY : uses
  CAMPAIGN ||--o{ CAMPAIGN_CONTACT : targets
  CAMPAIGN_CONTACT }o--|| CONTACT : is
  CALL }o--|| TENANT : belongs_to
  CALL }o--o| CAMPAIGN_CONTACT : attempt_of
  CALL }o--|| PHONE_NUMBER : via
  CALL }o--o| CONTACT : with
  CALL }o--|| PLAYBOOK_VERSION : ran
  CALL }o--|| PERSONA_VERSION : spoke_as
  CALL }o--o| CONSENT_RECORD : relied_on
  CALL ||--o{ CALL_EVENT : logs
  CALL ||--o{ TOOL_INVOCATION : made
  CALL ||--o{ USAGE_RECORD : bills
  TENANT ||--o{ WEBHOOK_ENDPOINT : registers
  WEBHOOK_ENDPOINT ||--o{ WEBHOOK_DELIVERY : sends
  TENANT ||--o{ COMPLAINT_CASE : handles
  CONTACT ||--o{ DATA_SUBJECT_REQUEST : raises
```

### 8.4 Per-call persona and role selection (runtime)

No platform offers this declaratively. The closest mechanisms are Bland's persona `pathway_conditions`, Retell's `override_agent_id` plus `agent_override`, Vapi's `assistant-request`, Synthflow's `override_model_id`, and ElevenLabs' `conversation_config_override` plus `branch_id`. The canonical flow:

**Outbound (campaign or API):**
1. Resolve the contact.
2. **Run pre-dial gates:** DNC; consent record valid for the playbook's purpose; DND scrub if promotional; calling window in the callee's timezone; CLI series and A2P declaration match the purpose; tenant concurrency and CPS.
3. Prefetch the CRM fields listed in CrmMapping.
4. Evaluate the RoutingPolicy rules to get the (playbook tag → version, persona version, overrides).
5. Freeze `persona_selection` and `compliance_snapshot` on the Call.
6. Dial (Plivo Voice API, or Exotel Connect with a StreamUrl carrying a signed call token).
7. The bot loads the frozen config.

There is no latency budget before dialling.

**Inbound:**
1. The carrier hits the answer URL.
2. Look up the tenant from the called number, and the contact from the caller.
3. Prefetch the CRM with a hard timeout.
4. Evaluate the RoutingPolicy (on timeout, use `on_crm_timeout`).
5. Return the stream instruction.
6. The bot plays the disclosure line from the selected persona in the detected or preferred language.

Keep the whole path well under the carrier's setup budget. Vapi's documented precedent is a 7.5 s share of a 15 s carrier cap; Retell's is a 10 s default per attempt.

**Mid-call switching:** handoff tools (for example from "recruiter" to "scheduler") swap PlaybookVersion and, optionally, PersonaVersion. Record each switch in `active_agent_history`. LiveKit's handoff and Pipecat Flows node transitions both support this.

### 8.5 Variable resolution order (lowest precedence first)

1. Playbook defaults
2. Deployment-tag values
3. Tenant constants and secrets (secrets are header-only, following ElevenLabs' `secret__` rule)
4. **CRM contact fields (prefetch)**
5. Campaign-contact or API request values
6. Routing-rule overrides
7. Values collected mid-call (tool-response maps, extraction)
8. Live-call overrides

This follows Retell's documented order ([dynamic variables](https://docs.retellai.com/build/dynamic-variables.md)), with routing overrides added.

System variables: now (tenant timezone), call_id, direction, user_number, agent_number, contact.*, persona.display_name, session_duration.

**[D]** Retell's variables are strings only and missing ones stay as the literal `{{x}}`. **Use typed variables, render with Liquid, and fail visibly when a required variable is missing.**

### 8.6 Event catalogue

- **Blocking** (a response contract with an SLA): `call.inbound` (route, variables, reject), `tool.call`, `transfer.destination_request`, `campaign.predial` (allow or skip).
- **Async:** `call.status_updated`, `call.started`, `call.transcript_updated`, `call.transfer.*`, `call.ended` (no analysis), `call.analyzed` (with analysis; Retell makes this split), `call.failed_to_initiate`, `campaign.*`, `contact.consent_changed`, `contact.opted_out`, `crm.sync_failed`, `compliance.flag_received`.

---

## 9. Compliance checklist as product features (TRAI + DPDP)

**Commencement.**
- TCCCPR (Third Amendment) 2026 dates count from Gazette publication. If that matches the 18-Sep-2026 release (UNVERIFIED), they fall around **18-Oct** (30 days), **17-Nov** (60 days) and **17-Dec-2026** (90 days).
- DPDP: Rules 1, 2 and 17–21 have applied since 13-Nov-2025. **Rule 4** applies from 13-Nov-2026. **Rules 3, 5–16, 22 and 23** apply from **13-May-2027** ([DPDP Rules G.S.R. 846(E)](https://www.meity.gov.in/static/uploads/2025/11/53450e6e5dc0bfa85ebd78686cadad39.pdf)).
- Until 13-May-2027 the IT (SPDI) Rules 2011, which define sensitive personal data, presumably still apply (UNVERIFIED).

**Key legal facts behind the checklist**
- **An AI agent is an A2P call** (clause 2(ea)). TRAI refused to exclude calls with a live agent, saying networks cannot tell "the voice of an actual human" from "a pre-recorded or artificially generated human voice". TRAI has **no explicit AI-disclosure mandate** (Explanatory Memorandum 5.D.iii–iv).
- **The reg 35A A2P termination charge** is up to ₹0.05/min, charged by the terminating operator to the originating operator. It is capped at the terminating operator's lowest sender tariff. It is **exempt for 140xx, 1600xx and 1601xx (and other designated series)**. **The exemption covers only the charge, not the declaration duty.**
- **Enforcement** (regs 25(5)–(6) and 21A):
  - Triggers: 5 or more complaints from unique recipients in 10 days, or 3 or more plus an AI flag, means immediate suspension of the resources used.
  - Confirmed violations: the first bars **all PRI/SIP trunks and SIMs under that KYC at every operator for 15 days**. Later ones mean 1-year disconnection plus blacklisting.
  - AI-flag path: 5 or more flagged CLIs in 10 days means KYC re-verification, then physical KYC plus a 15-day bar, then 1-year action.
  - Restoration: ₹5,000 per resource, with **each DID counted separately**, capped at ₹5 lakh (reg 29).
  - Intermediaries whose CLIs are misused by a principal entity face action against their own telecom resources (Explanatory Memorandum 5.D.vi).
- **Recruiting calls are "specified messages".** Telecommunications Act 2023 s.28(1) covers messages "offering, advertising or promoting … employment opportunity". The penalty is in the **Third Schedule, item 3**: up to ₹50,000 for a first offence, and up to ₹2 lakh per later instance and/or suspension ([Gazette](https://egazette.gov.in/WriteReadData/2023/250880.pdf), 24-Dec-2023). s.28 in force since 26-Jun-2024 is UNVERIFIED.
- **Default promotional window:** time bands 00–06, 06–08, 08–10 and 21–24 are "default OFF for all customers" (TCCCPR 2018 Schedule II), so the default window is **10:00–21:00 IST**. No statutory window applies to service or transactional calls ([TCCCPR 2018](https://www.trai.gov.in/sites/default/files/2024-09/RegulationUcc19072018.pdf)).
- **Consent definitions (2026):**
  - Relationship = an existing business relationship, **an enquiry within 7 days** (written or digital, kept verifiable), or **an application within 3 months**.
  - Service call = either (i) about a product the customer bought, with no consent needed, or (ii) facilitating an ongoing transaction, which needs explicit consent valid for **7 days**.
  - Transactional = within **30 minutes** of a transaction the customer started.
  - TRAI consent does not replace DPDP consent.

### 9.1 Checklist

| # | Product feature | What it implements | Basis | Applies from | Phase |
|---|---|---|---|---|---|
| 1 | **Per-tenant number ownership.** CLIs are held under the tenant's own KYC and DLT principal-entity registration (Plivo Reseller compliance application per tenant). No shared platform CLI pool | Isolates enforcement, which is applied by KYC across all trunks | TCCCPR 3rd Amdt EM 5.D.vi; regs 25(6), 21A | Now | MVP |
| 2 | **Sender registration gate.** Commercial calls are blocked unless the tenant is registered as a Sender with an access provider | "No Sender, who is not registered … shall make any commercial communication" | Reg 3(2) (2025) | In force | MVP |
| 3 | **A2P declaration registry.** Record the CLI ranges and purposes declared to the OAP and DLT reference; **hard-block dialling from undeclared CLIs** | Undeclared A2P call = UCC | Reg 4 (2026) | ~17-Nov-2026 | Before Nov |
| 4 | **Purpose tag → number-series enforcement.** Every playbook and campaign carries promotional, service, transactional or government. Promotional → 140xx only. Service/transactional → 1600 (BFSI/Govt), 1601 (eligible sectors) or a declared 10-digit number. Block mismatches. Recruiting defaults to promotional unless a relationship or explicit consent is on file | Wrong series is a violation | 2025 Amdt EM para 50; Direction 10-Aug-2026; Plivo india-calling | In force | MVP |
| 5 | **Script-drift guardrail.** A runtime check stops service calls from drifting into promotion; flag it in analysis | "No promotional content shall be mixed" | Reg 22(1)(i)(A) (2025) | In force | MVP |
| 6 | **Consent ledger (TRAI regime).** Types, evidence artifact, validity windows (7-day enquiry, 3-month application, 7-day ongoing-service consent, 30-minute transactional), revocation, and export to the TRAI Consent Register once the tenant's sector is onboarded | Explicit or inferred consent; legacy consent counts only if registered | Regs 2(k), 2(y), 2(bb), 2(bh), 2(bt) | ~18-Oct-2026 | MVP |
| 7 | **DND and preference scrub** before promotional calls: categories, BLOCK PROMO, time bands and day types, via carrier or DLT. Plus a tenant DNC list and a platform-wide DNC list | Preferences bind promotional calls; explicit consent overrides DND | TCCCPR Schedule II (as amended) | In force | MVP if promotional |
| 8 | **Calling-window engine** in the callee's timezone: promotional default 10:00–21:00, or the callee's opted-in bands. Configurable conservative windows for service calls (policy); day-type and holiday calendars | Default-OFF bands | TCCCPR 2018 Sch. II item 3 | In force | MVP |
| 9 | **Pacing and anti-flag monitor.** Per-CLI volume and velocity caps; spread load across declared CLIs; ingest OAP flag notices by SMS or email; auto-pause campaigns on a flag; request unflagging | AI/ML flagging uses volume, velocity, diversity, duration and temporal signals | Reg 21A; Direction 27-Feb-2026 | ~18-Oct / ~17-Dec-2026 | Before Oct |
| 10 | **Complaint and flag case console** with SLA timers: reply to an OAP notice within 5 business days; OAP decides a representation within 7 business days; TRAI appeal within 60 days; Plivo opt-in proof within 5 business days | Avoid suspension | Regs 25, 29; [Plivo UCC](https://plivo.com/docs/voice/concepts/ucc-management) | ~18-Oct-2026 | MVP |
| 11 | **Immutable per-call compliance snapshot**, kept for **2 years or more**: purpose, CLI, series, consent reference, scrub result, window check, disclosures played, recording flag | Evidence; operators keep 2-year complaint histories | Reg 24(3)–(4) (2026); DPDP s.6(10) | Now | MVP |
| 12 | **Media anchoring guard.** All SIP and WebSocket termination and media in India (Pipecat Cloud ap-south, AWS Mumbai or LiveKit India). Config validation rejects non-India endpoints for +91 traffic | Calls fail with hangup 4590 or 2070 | [Plivo](https://plivo.com/docs/voice-agents/sip-trunking/deploy/calling-in-india) | In force | MVP |
| 13 | **Credential-compromise runbook** per tenant: rotate keys within 3 business days, prompt a police complaint within 3 business days, review headers and templates within 10 business days | Required of Senders | Reg 22(1)(a) (2026) | ~18-Oct-2026 | Before Oct |
| 14 | **A2P charge line in billing.** Pass the reg 35A charge through when the carrier bills it; exempt designated series | Cost transparency | Reg 35A | ~17-Nov-2026 | Before Nov |
| 15 | **Opening disclosure** in the callee's language: tenant brand, purpose, and that this is an automated assistant, with an offer to transfer to a human. Played verbatim, which is a reason to stay cascaded | Not mandated by TRAI; supports DPDP "informed" consent and the UCC anti-deception proviso | DPDP s.6; TCCCPR 2(bw) | Product default | MVP |
| 16 | **Recording notice and opt-out** before recording starts: continue unrecorded or transfer. Log the notice version | TRAI does not mandate or forbid recording; DPDP notice applies | Third Amdt EM; DPDP s.5 | Now (policy) | MVP |
| 17 | **Role mapping and DPA.** Tenant = Data Fiduciary; platform = Data Processor for tenant data and Fiduciary for its own account data. Standard DPA; processing only under a valid contract | The fiduciary stays responsible "irrespective of any agreement" | DPDP s.8(1)–(2) | Contract now; duties 13-May-2027 | MVP |
| 18 | **Notice engine.** A short spoken notice plus an SMS or WhatsApp link with the full Rule 3 notice (itemised data, purposes, how to withdraw, rights, how to complain to the Board), in English or an Eighth Schedule language, versioned | Standalone, plain-language notice | DPDP s.5, Rule 3 | 13-May-2027 (build early) | V2 |
| 19 | **DPDP consent capture** on the call through a clear affirmative action (spoken yes or DTMF, recorded). **Withdrawal as easy as giving it** (a "stop" intent). Processors stop on withdrawal. Burden-of-proof ledger (DPDP regime records in #6) | Consent must be "free, specific, informed, unconditional and unambiguous" | DPDP s.6(1),(4),(6),(10) | 13-May-2027 | V2 |
| 20 | **Opt-out intent handling.** "Stop calling", "don't record" and "unsubscribe" update DNC and consent immediately and write back to the CRM | Revocation | TCCCPR consent; DPDP s.6(4) | Now | MVP |
| 21 | **Legitimate-use and emergency path.** Emergency escalation (s.7(f)); data voluntarily provided (s.7(a)) | Processing without consent | DPDP s.7 | 13-May-2027 | MVP (safety) |
| 22 | **Security baseline:** encryption in transit and at rest, tokenised phone numbers, per-tenant RBAC, reviewed access logs, backups, **logs kept 1 year** | Minimum safeguards; penalty up to ₹250 cr | DPDP s.8(5), Rule 6; Schedule | 13-May-2027 (SPDI until then) | MVP |
| 23 | **Retention and erasure engine** per tenant and data class. Erase on withdrawal or once the purpose is served, cascading to sub-processors (STT, TTS, LLM), with deletion certificates. **Minimum 1-year retention of personal data, traffic data and processing logs** | Storage limitation plus minimum log retention | DPDP s.8(7)–(8), Rule 8(3) | 13-May-2027 | V2 |
| 24 | **Breach pipeline.** Detect, notify the tenant immediately, and provide templates so the tenant can notify affected people "without delay" and send the Board its detailed report **within 72 hours** | Breach notification; penalty up to ₹200 cr | DPDP s.8(6), Rule 7 | 13-May-2027 | V2 |
| 25 | **Rights-request APIs** (access, correction, erasure, **nomination**) routed to the tenant. Published grievance period of **≤90 days** | Data principal rights; nomination matters for users who may become unable to act | DPDP ss.11–14, Rule 14 | 13-May-2027 | V2 |
| 26 | **Vulnerable-person handling:** a guardian-managed flag with verification of a court, authority or National Trust appointment (a paying child is not automatically a guardian); a minor flag with verifiable parental consent | Guardian and child rules | DPDP s.9, Rules 10–11 | 13-May-2027 | V2 |
| 27 | **Data minimisation and accuracy.** Prefetch only the mapped CRM fields; redact sensitive details from logs and prompts where possible; store the persona-selection inputs digest | Only necessary data; accuracy where data drives decisions | DPDP s.6(1), s.8(3) | 13-May-2027 | MVP |
| 28 | **Sub-processor and cross-border register**, plus a per-tenant India-processing mode (Sarvam STT/TTS/LLM) and a kill switch in case a s.16 restriction or Significant Data Fiduciary localisation lands | Blacklist-model transfers; Rule 15 conditions | DPDP s.16, Rules 13(4), 15 | 13-May-2027 | V2 |
| 29 | **Consent Manager hook** (optional): accept consent artifacts from registered Consent Managers | Consent through a Consent Manager | DPDP s.6(7)–(9), Rule 4 | 13-Nov-2026 | Later |

### 9.2 Example use-case mapping

| Use case | TRAI classification | Number | Consent | DPDP notes |
|---|---|---|---|---|
| **Recruiting outbound** | "Specified message" (employment opportunity) and commercial communication | Declared 10-digit number if a relationship or explicit consent exists; otherwise **140xx + DLT + DND scrub + 10:00–21:00** | An application within 3 months or an enquiry within 7 days gives inferred consent; otherwise explicit consent. Cold or scraped lists are high-risk. Whether an applicant "relationship" makes this a service call is a legal interpretation (UNVERIFIED) | Candidate data; notice and consent |
| **Customer check-ins** | Service call (i) to the tenant's own customer: no explicit consent needed, but it is still A2P, so declare the CLI | Declared 10-digit, or 1601-series where the sector is eligible; subject to the reg 35A charge and to AI flagging | Service relationship | Notice to the person called; emergency escalation under s.7(f) |
| **Inbound helpline** | Not UCC | Toll-free or landline DID | n/a | Notice and recording disclosure; s.7(f) for emergencies |

---

## 10. Unverified items

**Research-method caveat.** The web-search budget ran out in every lane. Almost all facts come from first-party pages, and few were checked against a third party. Every Indic accuracy and latency claim is vendor-reported.

**Regulation**
- The exact Official Gazette date of TCCCPR (Third Amendment) 2026. This fixes the 30/60/90-day start dates (about 18-Oct, 17-Nov and 17-Dec-2026 if the Gazette date is 18-Sep).
- Whether carriers (Exotel, Plivo) pass through the reg 35A charge, and whether they already use A2P declaration forms.
- Whether recruiting calls to applicants count as relationship-based (inferred consent) or need 140-series numbers. This is a legal interpretation.
- Whether the SaaS counts as a Telemarketer (RTM) or just a platform/processor under TCCCPR.
- Any Indian legal requirement to disclose that a caller is an AI. None was found; the disclosure is recommended as a product default.
- DoT OSP and VoIP-to-PSTN rules (background knowledge only).
- Commencement of Telecom Act s.28 (believed to be 26-Jun-2024) and whether DoT has made rules under s.28(2).
- Any 2026 change to DPDP timelines; any s.16 cross-border restriction; whether the Data Protection Board is operational; IT SPDI Rules details until 13-May-2027; the IT Rules labelling of "synthetically generated information".
- Details of TRAI's CRF Direction of 10-Dec-2025 (legacy-consent upload), and when non-bank sectors can use the Consent Register.
- Whether sending call audio to foreign STT or TTS APIs falls under media anchoring or only under DPDP cross-border rules.

**Telephony**
- Exotel per-minute, DID and AgentStream prices; KYC and number-activation times; sub-accounts and per-tenant KYC for resellers.
- Why some integration notes describe Exotel audio as "mulaw 8k" when the docs say 16-bit PCM.
- Whether Plivo's stream playback supports L16 at 16 kHz in both directions (needs a test).
- The SLA for Plivo 140/160-series provisioning.
- Tata Smartflo pricing and any number API. Ozonetel, Knowlarity and Airtel IQ streaming APIs.
- Indian DIDs on Telnyx or Vonage (assumed unavailable).
- Which LiveKit Cloud plan tier India region pinning needs. How well LiveKit SIP works with Exotel beyond the "tested" listing.

**Frameworks**
- Pipecat Cloud's tenant or sub-account model; pricing-page dates on Pipecat Cloud and LiveKit.
- Real voice-to-voice latency for Pipecat or LiveKit over Indian PSTN.
- jambonz, Dograh and Rapida multi-tenancy and Indian carrier support.
- Whether Bolna's OSS matches its hosted platform.
- Whether the LiveKit turn detector handles Hinglish or Indian languages beyond Hindi.
- Self-hosting compute cost per minute (the $0.002–0.004 figure is my estimate).

**Managed platforms**
- Vapi: org creation through the API; Exotel SIP interoperability.
- Bland: BYO LLM, India surcharge, Indian DIDs, persona switching by webhook.
- Synthflow: any per-minute price; Exotel.
- ElevenLabs:
  - Initiation-webhook timeout; the silence-discount >10 s threshold.
  - The Haiku 4.5 per-minute rate.
  - Batch calling on Exotel numbers (possible through an Exotel-backed `agent_phone_number_id`, but undocumented).
  - A reseller console.
  - Whether Exotel calls to the non-residency (US) endpoint violate media anchoring.
- OpenAI GPT-Live: Hindi and Hinglish quality; whether Exotel SIP supports Opus, SRTP and TLS.
- Twilio ConversationRelay regions. Gemini Live Vertex regions in India and context re-billing. Ultravox TTS inclusion, compliance and residency.
- Bolna: whether list prices include telephony; whether call-start dynamic agent selection exists.
- Sarvam Voice Agents: BYO model; pricing.

**Speech**
- TTFB and latency for Bulbul v3, Sonic 3.6, Deepgram, AssemblyAI, Chirp 3 HD, Azure and OpenAI.
- Saaras v4 WER at 8 kHz and on code-mix, and a head-to-head against named competitors.
- Prices for Sarvam voice cloning, Gnani and Smallest standalone.
- 8 kHz μ-law support in AssemblyAI and Chirp 3. Hindi on OpenAI live-transcribe and gpt-4o-mini-tts.
- India-hosted endpoints for Deepgram, ElevenLabs, Cartesia and AssemblyAI.
- Deepgram Nova-3 monolingual coverage per Indic language; Deepgram Flux TTS languages.
- How vendors count Devanagari characters for billing. The ₹88/$ rate. The 450 chars per call-minute assumption.
- The Sarvam cloning language count (13 in the changelog, 12 on the models page).

**LLMs**
- Low-effort or non-reasoning TTFT for Sonnet 5, GPT-6 Luna, Gemini 3.8 Flash and 3.5 Flash-Lite.
- Any Hindi or Hinglish tool-calling benchmark across Claude, GPT-6, Gemini and Sarvam. Sarvam's "90% pairwise win" is self-reported.
- Whether Anthropic will announce a Haiku 4.5 successor or deprecation soon.
- GPT-5.6 Terra and Luna prices (listed by ElevenLabs, Vapi and Retell, but not found on OpenAI's pricing page).
- Vertex and Azure India-region availability of Gemini 3.x, Claude, GPT-6 and gpt-realtime-2.1.
- The internal inconsistency in Gemini's docs on async function calling (3.1 Flash Live vs 3.8 Live).
- The Artificial Analysis gpt-oss provider table (about Aug 2025, low confidence).

---

## 11. Sources

All seen **2026-09-26** unless another date is given. The page date is noted where the page shows one.

**Frameworks**
- Pipecat: https://github.com/pipecat-ai/pipecat · https://pypi.org/pypi/pipecat-ai/json · https://github.com/pipecat-ai/pipecat/releases · https://docs.pipecat.ai/llms.txt · https://docs.pipecat.ai/pipecat/flows/introduction.md · https://docs.pipecat.ai/pipecat/flows/flow-configs.md · https://docs.pipecat.ai/server/services/serializers/exotel · https://raw.githubusercontent.com/pipecat-ai/pipecat/main/src/pipecat/serializers/exotel.py · https://docs.pipecat.ai/server/services/serializers/plivo · https://raw.githubusercontent.com/pipecat-ai/pipecat/main/src/pipecat/runner/utils.py · https://docs.pipecat.ai/api-reference/server/services/stt/sarvam.md · https://docs.pipecat.ai/api-reference/server/services/serializers/acefone.md · https://docs.pipecat.ai/api-reference/server/utilities/turn-detection/smart-turn-overview.md · https://github.com/pipecat-ai/smart-turn
- Pipecat Cloud: https://www.daily.co/pricing/pipecat-cloud/ (no page date) · https://docs.pipecat.ai/deployment/pipecat-cloud/guides/regions · https://docs.pipecat.ai/pipecat-cloud/guides/telephony/overview.md · https://docs.pipecat.ai/deployment/pipecat-cloud/guides/telephony/exotel-websocket · https://docs.pipecat.ai/pipecat-cloud/fundamentals/active-sessions.md
- LiveKit: https://github.com/livekit/agents · https://pypi.org/pypi/livekit-agents/json · https://github.com/livekit/agents/releases · https://docs.livekit.io/agents/logic/turns/turn-detector.md · https://docs.livekit.io/agents/logic/turns/adaptive-interruption-handling.md · https://docs.livekit.io/sip/ · https://docs.livekit.io/deploy/admin/regions/endpoints/ (SIP list updated 2026-03-13; region groups 2026-05-14) · https://docs.livekit.io/telephony/features/region-pinning/ · https://livekit.com/pricing (no page date) · https://docs.livekit.io/deploy/admin/quotas-and-limits.md · https://docs.livekit.io/deploy/custom/deployments.md · https://docs.livekit.io/agents/server/agent-dispatch.md · https://raw.githubusercontent.com/livekit/agents/main/livekit-agents/livekit/agents/voice/agent.py · https://docs.livekit.io/agents/logic/agents-handoffs/ · https://docs.livekit.io/agents/build/tools/ · https://docs.livekit.io/agents/models/realtime/ · https://docs.livekit.io/agents/models/stt/sarvam/
- Others: https://github.com/bolna-ai/bolna · https://www.jambonz.org/pricing · https://docs.jambonz.org/verbs/verbs/llm · https://github.com/TEN-framework/ten-framework/blob/main/LICENSE · https://github.com/TEN-framework/ten-framework/releases · https://github.com/dograh-hq/dograh · https://github.com/rapidaai/voice-ai · https://github.com/vocodedev/vocode-core

**Managed platforms**
- Vapi: https://vapi.ai/pricing · https://docs.vapi.ai/server-url/events · https://docs.vapi.ai/security-and-privacy/eu-region.md · https://docs.vapi.ai/faq.md · https://docs.vapi.ai/billing/manage-organizations-and-capacity.md · https://docs.vapi.ai/advanced/sip/sip-trunk.md · https://docs.vapi.ai/customization/multilingual.md · https://docs.vapi.ai/workflows/legacy-migration.md · https://docs.vapi.ai/outbound-campaigns/overview · https://docs.vapi.ai/outbound-campaigns/webhooks.md · https://docs.vapi.ai/assistants/dynamic-variables · https://docs.vapi.ai/assistants/versioning.md · https://docs.vapi.ai/customization/provider-keys.md · https://api.vapi.ai/api-json
- Retell: https://www.retellai.com/pricing (no page date) · https://docs.retellai.com/accounts/workspace.md · https://docs.retellai.com/features/inbound-call-webhook · https://docs.retellai.com/accounts/billing-exceptions.md · https://docs.retellai.com/deploy/international-call.md · https://docs.retellai.com/deploy/purchase-number.md · https://docs.retellai.com/api-references/create-phone-number.md · https://docs.retellai.com/deploy/custom-telephony.md · https://docs.retellai.com/build/language-support.md · https://docs.retellai.com/agent/multilingual.md · https://docs.retellai.com/general/compliance.md · https://docs.retellai.com/deploy/concurrency.md · https://docs.retellai.com/build/dynamic-variables.md · https://docs.retellai.com/agent/version.md · https://docs.retellai.com/integrations/crm-overview.md · https://docs.retellai.com/features/webhook-overview.md (spec revision 2026-09-14-b240eb0)
- Bland: https://www.bland.ai/pricing · https://docs.bland.ai/agents/sip.md · https://docs.bland.ai/api-v1/post/calls.md · https://docs.bland.ai/llms.txt
- ElevenLabs: https://elevenlabs.io/pricing/agents · https://elevenlabs.io/pricing/api · https://elevenlabs.io/docs/eleven-agents/phone-numbers/telephony/exotel · https://elevenlabs.io/docs/eleven-agents/customization/personalization · https://elevenlabs.io/docs/eleven-agents/customization/llm.md · https://elevenlabs.io/docs/eleven-agents/customization/llm/optimizing-costs · https://elevenlabs.io/docs/eleven-agents/phone-numbers/batch-calls.md · https://elevenlabs.io/docs/overview/administration/data-residency.md · https://elevenlabs.io/docs/help-center/other/what-languages-do-you-support.md · https://api.elevenlabs.io/openapi.json · https://elevenlabs.io/docs/api-reference/exotel/outbound-call
- Synthflow: https://synthflow.ai/pricing · https://docs.synthflow.ai/subaccounts · https://docs.synthflow.ai/stripe-overview (Stripe reselling removed 2026-09-15) · https://docs.synthflow.ai/set-up-pricing-and-rebilling · https://docs.synthflow.ai/general-configuration · https://docs.synthflow.ai/inbound-webhook · https://docs.synthflow.ai/version-control.md · https://docs.synthflow.ai/about-supported-languages.md
- OpenAI: https://developers.openai.com/api/docs/pricing · https://developers.openai.com/api/docs/models/gpt-live-1 · https://developers.openai.com/api/docs/guides/realtime-sip.md · https://developers.openai.com/api/docs/guides/live · https://developers.openai.com/api/docs/guides/live-delegation.md · https://developers.openai.com/api/docs/guides/your-data.md · https://developers.openai.com/api/docs/models/gpt-realtime-2.1 · https://developers.openai.com/api/docs/models/gpt-6-luna · https://developers.openai.com/api/docs/models/gpt-6-sol · https://developers.openai.com/api/docs/guides/function-calling
- Twilio: https://www.twilio.com/docs/voice/conversationrelay (last modified 2026-08-24) · https://www.twilio.com/en-us/voice/pricing/in · https://www.twilio.com/en-us/guidelines/in/voice · https://www.twilio.com/en-us/guidelines/in/regulatory
- Deepgram, Gemini, Ultravox, Bolna, Sarvam agents: https://deepgram.com/pricing · https://developers.deepgram.com/docs/voice-agent-llm-models.md · https://ai.google.dev/gemini-api/docs/pricing (updated 2026-09-24) · https://ai.google.dev/gemini-api/docs/live-guide · https://ai.google.dev/gemini-api/docs/models/gemini-3.8-live · https://www.ultravox.ai/pricing · https://docs.ultravox.ai/telephony/telephony-platforms.md · https://www.bolna.ai/pricing · https://www.bolna.ai/docs/enterprise/sub-accounts.md · https://www.bolna.ai/docs/buying-phone-numbers.md · https://www.bolna.ai/docs/providers · https://docs.sarvam.ai/conversations/build/models.md

**Indian telephony**
- Plivo: https://www.plivo.com/voice/pricing/in/ · https://www.plivo.com/sip-trunking/pricing/in/ · https://plivo.com/docs/voice/concepts/india-calling · https://plivo.com/docs/voice-agents/sip-trunking/deploy/calling-in-india · https://www.plivo.com/docs/voice/troubleshooting/hangup-causes · https://plivo.com/docs/numbers/rent-india-numbers · https://plivo.com/docs/numbers/compliance · https://plivo.com/docs/numbers/phone-numbers · https://plivo.com/docs/account/api/subaccount · https://plivo.com/docs/voice-agents/audio-streaming/xml/stream · https://plivo.com/docs/voice/concepts/india-concurrency · https://plivo.com/docs/voice/concepts/ucc-management · https://plivo.com/docs/voice/concepts/140-series-provisioning
- Exotel: https://support.exotel.com/support/solutions/articles/3000108630-working-with-the-stream-and-voicebot-applet (modified 16-Sep-2025) · https://github.com/exotel/Agent-Stream · https://developer.exotel.com/docs/agentstream/overview · https://developer.exotel.com/docs/agentstream/connect-voice-ai (returned 404 during the fact-check) · https://developer.exotel.com/docs/agentstream/streamkit-cloud · https://developer.exotel.com/docs/sip-trunking/dynamic-sip-trunking · https://developer.exotel.com/api/make-a-call-api · https://developer.exotel.com/docs/exophones/overview · https://support.exotel.com/support/solutions/articles/3000010956 (modified 31-Mar-2023) · https://support.exotel.com/support/solutions/articles/35760 (modified 11-Sep-2025) · https://exotel.com/pricing/enterprise-contact-center/ · https://developer.exotel.com/docs/references/changelog
- Tata and others: https://docs.smartflo.tatatelebusiness.com/docs/bi-directional-audio-streaming-integration-document.md (updatedAt 2025-10-10) · https://docs.smartflo.tatatelebusiness.com/llms.txt · https://telnyx.com/pricing/numbers/in · https://www.ozonetel.com/ · https://www.knowlarity.com/

**Speech**
- Sarvam: https://www.sarvam.ai/api-pricing · https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe/ws · https://docs.sarvam.ai/api-reference-docs/text-to-speech/stream · https://docs.sarvam.ai/api-reference-docs/changelog · https://docs.sarvam.ai/changelog · https://sarvam.ai/blogs/asr (2026-02-10) · https://sarvam.ai/blogs/introducing-saaras-v4 (2026-08-24) · https://sarvam.ai/blogs/bulbul-v3 (2026-02-05) · https://docs.sarvam.ai/api-reference-docs/getting-started/models/bulbul
- Others: https://developers.deepgram.com/docs/models-languages-overview · https://developers.deepgram.com/docs/flux/language-prompting · https://developers.deepgram.com/docs/encoding.md · https://developers.deepgram.com/docs/tts-models · https://www.assemblyai.com/pricing · https://www.assemblyai.com/docs/faq/language-support-for-real-time-transcription.md · https://docs.cloud.google.com/speech-to-text/docs/models/chirp-3 (updated 2026-09-24) · https://cloud.google.com/speech-to-text/pricing · https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd (updated 2026-09-24) · https://cloud.google.com/text-to-speech/pricing · https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=stt · https://prices.azure.com/api/retail/prices · https://elevenlabs.io/docs/overview/capabilities/speech-to-text.md · https://elevenlabs.io/docs/overview/models · https://raw.githubusercontent.com/elevenlabs/elevenlabs-python/main/src/elevenlabs/types/text_to_speech_output_format_enum.py · https://docs.cartesia.ai/build-with-cartesia/tts-models/latest · https://docs.cartesia.ai/pricing · https://cartesia.ai/pricing · https://www.gnani.ai/speech-to-text-api · https://www.gnani.ai/text-to-speech-api · https://docs.smallest.ai/waves/documentation/speech-to-text-pulse/overview · https://docs.smallest.ai/waves/documentation/text-to-speech-lightning/overview · https://smallest.ai/pricing · https://www.rime.ai/pricing · https://artificialanalysis.ai/speech-to-text · https://artificialanalysis.ai/text-to-speech/leaderboard

**LLMs**
- https://platform.claude.com/docs/en/about-claude/pricing · https://platform.claude.com/docs/en/about-claude/models/overview · https://platform.claude.com/docs/en/about-claude/model-deprecations · https://platform.claude.com/docs/en/build-with-claude/prompt-caching · https://platform.claude.com/docs/en/build-with-claude/effort · https://platform.claude.com/docs/en/build-with-claude/multilingual-support · https://platform.claude.com/docs/en/manage-claude/data-residency · https://platform.claude.com/docs/en/build-with-claude/claude-in-amazon-bedrock · https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-latency · https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-opus-5-5.html · https://artificialanalysis.ai/models/claude-4-5-haiku · https://artificialanalysis.ai/models/claude-sonnet-5 · https://ai.google.dev/gemini-api/docs/thinking · https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash · https://console.groq.com/docs/models · https://inference-docs.cerebras.ai/models/overview · https://inference-docs.cerebras.ai/models/openai-oss · https://docs.sarvam.ai/api/getting-started/models/sarvam-105b · https://www.sarvam.ai/blogs/sarvam-30b-105b (2026-03-06) · https://github.com/sierra-research/tau2-bench/tree/main/web/leaderboard/public/submissions · https://taubench.com/ · https://sierra.ai/blog/tau-voice-benchmarking-real-time-voice-agents-on-real-world-tasks (2026-05-01)

**Regulation**
- TRAI TCCCPR (Third Amendment) Regulations 2026, No. 05 of 2026 (18-Sep-2026): https://www.trai.gov.in/sites/default/files/2026-09/Regulation_18092026.pdf · PR 119/2026 (18-Sep-2026): https://www.trai.gov.in/sites/default/files/2026-09/PR_No119of2026.pdf · Regulations index: https://www.trai.gov.in/release-publication/regulations
- TCCCPR 2018 (19-Jul-2018): https://www.trai.gov.in/sites/default/files/2024-09/RegulationUcc19072018.pdf · Second Amendment 2025 (12-Feb-2025): https://www.trai.gov.in/sites/default/files/2025-02/Regulation_12022025.pdf
- TRAI Directions: 1601 series (10-Aug-2026): https://trai.gov.in/sites/default/files/2026-08/Direction_10082026.pdf · PR 113/2026 (10-Aug-2026): https://www.trai.gov.in/sites/default/files/2026-08/PR_No113of2026_1.pdf · 1600 adoption (19-Nov-2025): https://trai.gov.in/sites/default/files/2025-11/Direction_19112025.pdf · IRDAI (16-Dec-2025): https://trai.gov.in/sites/default/files/2025-12/Direction_16122025.pdf · CRF pilot (13-Jun-2025): https://trai.gov.in/sites/default/files/2025-06/Direction_13062025.pdf · AI flagging (27-Feb-2026): https://trai.gov.in/sites/default/files/2026-02/Direction_27022026.pdf
- Telecommunications Act 2023 (Gazette 24-Dec-2023): https://egazette.gov.in/WriteReadData/2023/250880.pdf
- DPDP Rules 2025, G.S.R. 846(E) (13-Nov-2025): https://www.meity.gov.in/static/uploads/2025/11/53450e6e5dc0bfa85ebd78686cadad39.pdf · DPDP Act 2023: https://www.meity.gov.in/static/uploads/2024/06/2bf1f0e9f04e6fb4f8fef35e82c42aa5.pdf · Commencement phases (secondary): https://en.wikipedia.org/wiki/Digital_Personal_Data_Protection_Act,_2023
