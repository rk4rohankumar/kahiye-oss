# Kahiye call architecture

How one inbound call to kahiye-dev-1 (090000 00001) moves through the platform after sub-projects 1a-1c, which library owns each layer, and what the remaining sub-projects add. Figures come from the 1c acceptance call (ADR 0001).

## 1. Setting up the call

```mermaid
sequenceDiagram
    autonumber
    participant Phone as Caller's phone
    participant Plivo as Plivo India (anchored, Mumbai)
    participant Engine as Engine (FastAPI)
    participant DB as Postgres 17 (RLS)
    participant Store as MinIO / S3

    Phone->>Plivo: dials 090000 00001
    Plivo->>Engine: answer webhook (POST, X-Plivo-Signature-V3)
    Note over Phone,Engine: caller hears silence until the XML returns, hard cap 1.8 s<br/>(network gives up after ~10-14 s)
    Engine->>DB: resolve_inbound_number() → tenant, default agent, persona
    Engine->>Engine: prepare_call() → compile_call() → CompiledCall
    Engine->>DB: reserve_engine_slot(), insert call row
    Engine-->>Plivo: Stream XML with signed media token (65 ms measured)
    Plivo->>Engine: media WebSocket (upgrade signed over http://)
    Engine->>DB: claim media once
    Engine->>Store: load prerendered disclosure audio
    Engine-->>Phone: disclosure, then greeting (first audio 426 ms)
```

## 2. The live conversation (one Pipecat 1.12 pipeline per call)

```mermaid
flowchart LR
    P[Plivo stream<br/>μ-law 8 kHz] --> S[PlivoFrameSerializer<br/>→ PCM 16 kHz]
    S --> STT[Sarvam saaras:v4<br/>server VAD, fast partials]
    STT --> T[Turn taking, profile pstn_c<br/>MinWords start, Sarvam-driven stop]
    T --> LLM[Claude Haiku 4.5<br/>Pipecat Flows, end_call tool]
    LLM --> TTS[Sarvam Bulbul v3<br/>8 kHz]
    TTS -->|playAudio, real-time paced| S
    T -.->|barge-in: interruption → clearAudio| S
    C[play_cached opener<br/>disclosure from audio cache] -.-> S
    S -.-> R[AudioBufferProcessor<br/>stereo recording]
    T -.-> O[Observers and transcript collectors<br/>latency, interruptions → Postgres]
```

Silero VAD (onnxruntime) still runs locally, but only to time STT latency and for the min-speech barge-in rule; Sarvam's server VAD ends turns. Measured reply time: 2.15 s typical, 2.4 s slowest 5% (server side).

## 3. After the caller hangs up

```mermaid
flowchart LR
    E[Engine: call ends<br/>end_call, hangup, silence] --> F[finalise_call<br/>exactly once, either order;<br/>carrier_error reclassified]
    H[Plivo hangup webhook<br/>billing, cause code] --> F
    F --> SL[Release engine slot]
    F --> UP[Upload stereo recording<br/>boto3 → S3, retention 90d]
    F --> Q[Queue postcall job]
    Q --> W
    subgraph W[Worker role: procrastinate on Postgres]
        PC[postcall: stub now, full in SP6]
        RC[reconciler: leaked slots, lost calls,<br/>CDR fill for lost webhooks]
        AP[audio.prerender: disclosure, greeting, fillers via Sarvam REST]
    end
```

## Which library owns each layer

| Layer | Library or service | What it does here |
|---|---|---|
| Telephony carrier | Plivo India (REST + XML) | Number, anchored media, answer/hangup webhooks, Stream, Transfer, Make Call |
| Webhooks and API | FastAPI 0.141 + uvicorn | Answer, hangup and stream-status routes; `/live`, `/ready` |
| Signature check | native HMAC (plivo SDK as test oracle) | V3 signatures on webhooks and the media upgrade |
| Media pipeline | Pipecat 1.12 | Serializer, WebSocket transport, aggregators, interruption, recorder, observers |
| Conversation flow | pipecat.flows | One-node flow now; multi-step flows in SP3 |
| Speech to text | Sarvam saaras:v4 realtime | Hindi/Hinglish code-mix, server-side endpointing |
| LLM | Anthropic SDK, Claude Haiku 4.5 | Replies and tool calls such as `end_call` |
| Text to speech | Sarvam Bulbul v3 | Live replies (WebSocket) and prerendered clips (REST via httpx) |
| Local VAD | Silero via onnxruntime | Latency timing and the min-speech barge-in rule |
| Call data | Postgres 17, SQLAlchemy async, psycopg, Alembic | Calls, turns, events, slots; per-tenant row-level security |
| Background jobs | procrastinate | postcall, reconciler, audio prerender, on Postgres |
| Files | boto3 → MinIO (dev) / S3 (prod) | Recordings, audio cache |
| Secrets | AES-GCM local KMS (dev) / AWS KMS (prod) | Encrypted tenant carrier credentials |
| Contracts | Pydantic 2 | AgentConfig, PersonaConfig, CompiledCall, TurnProfile |
| Texts | Liquid templates in `locales/` | Disclosure, greeting, fillers per locale |
| Logs and CLI | structlog (JSON, phones masked), Typer | `kahiye` commands: migrate, seed-dev, audio prerender |
| Dev ingress | ngrok (reserved domain) | Public URL for Plivo; replaced by an AWS ALB at deploy |

## What the remaining sub-projects add

```mermaid
flowchart TB
    subgraph Done
        A1[1a Real-carrier spike] --> A2[1b Skeleton] --> A3[1c Inbound]
    end
    A3 --> D[1d Outbound<br/>POST /v1/calls, dial job, DNC / A2P / window gates, Make Call]
    D --> S2[2 Real-line audio<br/>20+ reviewed calls, turn-profile tuning]
    S2 --> S3[3 Agent runtime<br/>full compiler, Flows, transfer to human, webhooks]
    S3 --> S4[4 Builder UI and first deploy<br/>Next.js, own login, AWS ALB/EC2/RDS/S3]
    S4 --> S5[5 Callee data and routing<br/>lookup API, contacts, routing rules]
    S5 --> S6[6 Integrations and post-call<br/>HTTP tools, extraction, human fallback, consent]
    S6 --> S7[7 Outbound campaigns<br/>pacing, compliance gates]
    S7 --> S8[8 Rich memory<br/>facts, relationships, trends]
    S8 --> S9[9 Go-live and after<br/>24x7 hosts, staging, load test, evals, DPDP]
```
