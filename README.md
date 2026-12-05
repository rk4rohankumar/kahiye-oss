# Kahiye

Kahiye is a multi-tenant voice-AI platform for Indian telephony. It answers and places phone calls, looks up the caller in the tenant's own systems, picks an agent and persona for them, holds a Hindi, English or Hinglish conversation, and records what happened.

- **One platform, many tenants.** Each tenant gets its own numbers, agents, personas, API keys and data, isolated by Postgres row-level security.
- **A call is configuration, not code.** Agents are versioned configs (flows, tools, routing rules) that a tenant builds and publishes from the dashboard or the API.
- **Built for PSTN in India.** Plivo India carrier with anchored media, 8 kHz μ-law, Sarvam speech-to-text and text-to-speech for Indic languages, and turn-taking tuned on real phone lines.

> **Status: early.** The platform runs real calls end to end, but it hasn't had a third-party security review and the API can still change. Treat it as pre-1.0.

## How it works

```mermaid
flowchart LR
    Phone[Caller] <--> Plivo[Plivo India]
    Plivo <-->|webhooks + media WebSocket| Engine
    subgraph Kahiye
        API[api<br/>FastAPI] --- DB[(Postgres 17<br/>row-level security)]
        Engine[engine<br/>Pipecat pipeline per call] --- DB
        Worker[worker<br/>procrastinate jobs] --- DB
        Engine --- S3[(S3 / MinIO)]
        Worker --- S3
    end
    Web[web<br/>Next.js dashboard] --> API
    Engine -->|signed lookups| Tenant[Tenant's systems]
```

One Python package runs as three roles:

| Role | Port | What it does |
|---|---|---|
| `api` | 8000 | Public REST API, dashboard backend, auth, tenants, agents, outbound call requests |
| `engine` | 8101 | Carrier webhooks and the live call: one Pipecat pipeline per call (STT → turn-taking → LLM → TTS) |
| `worker` | none | Background jobs: post-call processing, audio prerendering, reconciliation of lost calls and leaked slots |

The `web` dashboard (Next.js) runs on port 3000. Its builder can test an agent from the browser over WebRTC, so you don't need a phone number to try it.

For the full call path, with timings measured on a real line, see [docs/architecture/call-flow.md](docs/architecture/call-flow.md).

## Stack

| Layer | Choice |
|---|---|
| Server | Python 3.13, FastAPI, Pipecat 1.12, SQLAlchemy (async), Alembic, procrastinate, uv |
| Speech | Sarvam saaras (STT) and Bulbul (TTS); Silero VAD locally |
| LLM | Anthropic Claude |
| Carrier | Plivo India |
| Data | Postgres 17 with row-level security; S3 (MinIO locally) |
| Web | Next.js 16, React 19, Tailwind CSS 4, TypeScript, yarn 4 |

## Quick start (browser only, no phone number)

You need macOS or Linux, Docker, [uv](https://docs.astral.sh/uv/), Node 24+ with Corepack, and your own Anthropic and Sarvam API keys.

```bash
git clone https://github.com/rk4rohankumar/kahiye-oss.git kahiye
cd kahiye
cp server/.env.example server/.env   # fill in keys: see the setup guide
cp .env.example .env

(cd server && uv sync)
yarn --cwd web install

docker compose -f compose.dev.yml up -d --wait
(cd server && uv run kahiye bootstrap-db && uv run kahiye migrate)

# terminal 1: api, engine, worker
uv run --project server honcho -e /dev/null -f Procfile.dev start api engine worker
# terminal 2: dashboard (must be port 3000)
PORT=3000 yarn --cwd web dev
```

Then create a platform admin, sign in at http://localhost:3000, create a tenant, a persona and an agent, publish it and click **Test call**. The [setup guide](docs/runbooks/collaborator-setup.md) walks through every step, including how to generate the local keys and how to make real phone calls.

## Repository layout

| Path | Contents |
|---|---|
| `server/` | The `kahiye` Python package (`src/kahiye`), migrations, tests and evals |
| `web/` | The Next.js dashboard, with Vitest and Playwright tests |
| `contracts/` | Published tenant contracts: OpenAPI, JSON schemas, webhook signature vectors, conformance cases. Generated from the server; CI fails if they drift |
| `examples/` | A sample lookup server, a webhook sink and example agent configs |
| `docs/` | Architecture, ADRs, runbooks and experiment results |
| `spike/` | The original carrier spike, kept for reference |

## Integrating your systems

A tenant connects Kahiye to its own systems through a signed lookup API (who is calling and what do we know about them) and, soon, HTTP tools and webhooks. The contract is in [contracts/tenant-integration.md](contracts/tenant-integration.md), and [examples/lookup-server](examples/lookup-server) is a working reference.

## Development

```bash
make lint        # ruff, pyright, import-linter layer rules
make test        # server test suite (testcontainers; no real providers or HTTP)
make web-test    # typecheck, lint, vitest
make web-e2e     # Playwright on an isolated stack
make gen         # regenerate contracts/ and the web API types after API changes
```

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report security issues privately as described in [SECURITY.md](SECURITY.md), not in public issues.

## Running it in production

You are responsible for your own carrier KYC, telecom compliance and data-protection obligations. In India that includes TRAI rules for commercial calls (A2P declarations, DLT, calling hours, consent) and the DPDP Act for caller data. Kahiye has building blocks for these (disclosure audio, calling windows, recording retention, per-tenant isolation), but it doesn't make you compliant by itself.

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party attributions.
