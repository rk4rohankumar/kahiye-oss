# Contributing to Kahiye

Thanks for helping. This guide covers how to set up, what a good pull request looks like, and the rules that keep a telephony platform safe to work on in public.

## Before you start

- **Small fixes** (typos, docs, an obvious bug with a test): open a pull request directly.
- **Anything larger** (a new feature, a new provider, a schema or API change): open an issue first and describe what you want to change and why. Architecture decisions are recorded in [docs/adr](docs/adr); a change that reverses one needs a new ADR.
- **Security issues:** don't open an issue. Follow [SECURITY.md](SECURITY.md).

## Setting up

Follow the [setup guide](docs/runbooks/collaborator-setup.md). Start with Path A (browser calls only); you don't need a phone number, a Plivo account or ngrok to work on most of the code.

Use your own API keys. If you work on real phone calls (Path B), use a Plivo account and number that belong to you.

## Making a change

1. Fork the repository and create a branch from `main`.
2. Make your change, with tests.
3. Run the checks that cover what you touched:

   ```bash
   make lint        # ruff, ruff format, pyright, import-linter
   make test        # server tests
   make web-test    # web typecheck, lint, vitest
   make web-e2e     # Playwright, when you change dashboard flows
   ```

4. If you changed an API route, a schema or a contract, run `make gen` and commit the regenerated files in `contracts/` and `web/lib/api/schema.d.ts`. CI fails when they are out of date.
5. Open a pull request and fill in the template.

CI runs the same checks, plus a secret and PII scan of every commit and a dependency audit. A pull request can't be merged until CI is green.

## Code guidelines

### Server (Python)

- Python 3.13, managed with uv. Don't edit `uv.lock` by hand; use `uv add` or `uv lock`.
- `ruff` and `pyright` must pass with no new ignores unless you explain why in a comment.
- **Layer rules are enforced** by import-linter (`server/.importlinter`). For example, `kahiye.contracts` and the pure decision modules (`compiler`, `compliance`, `routing`) must not import the database, HTTP clients or Pipecat. If a rule blocks you, rethink the dependency rather than weakening the rule.
- **Tenant isolation is the most important property of the system.** Every tenant-owned table is protected by Postgres row-level security. New tables that hold tenant data need RLS policies and a test that one tenant can't read another's rows.
- Database changes go through an Alembic migration in `server/migrations`. Never edit a migration that is already on `main`.
- Tests never call real providers or make real HTTP requests. Use `respx` for HTTP, the recorded fixtures under `server/tests/fixtures` for carrier traffic, and testcontainers for Postgres and MinIO.

### Web (TypeScript)

- Next.js App Router, React Server Components by default; add `'use client'` only where you need state or interactivity.
- Tailwind CSS 4 with the CSS-first config in `app/globals.css`.
- Accessibility is part of done: semantic HTML, labelled controls, keyboard support and WCAG AA contrast. CI runs Lighthouse on the main flows.
- Use the generated API types in `lib/api/schema.d.ts`; don't hand-write request or response shapes.

### Docs

Write plainly and keep docs next to the thing they describe. If you change how something is set up or operated, update the runbook in the same pull request.

## Never commit these

Kahiye handles phone calls, so the CI scan is strict, and a leak in git history is hard to undo.

- **No secrets:** API keys, carrier auth tokens, the `KAHIYE_*` keys from your `server/.env`. Both `.env` files are gitignored; keep it that way.
- **No real phone numbers.** Use the reserved placeholder range (for example `+919000000001`) in code, tests, docs and fixtures.
- **No real call data:** recordings, transcripts, or carrier logs from real calls. Scrub captures before turning them into fixtures.
- **No customer or tenant names, hostnames or internal URLs**, including your own ngrok domain.

If you commit one of these by accident, don't just push a follow-up commit that deletes it. Rewrite your branch to remove it before opening the pull request, and rotate any credential that was exposed.

## Commits and pull requests

- Keep each pull request focused on one change. Separate refactors from behaviour changes.
- Write commit messages that say what changed and why, in the imperative ("Add retry to lookup client", not "Added retries").
- Explain in the pull request description how you tested the change. For call-path changes, say whether you tested on a browser call, a real phone call, or only in tests.
- Expect review comments. A maintainer may push small fixes to your branch.

## Licence

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE), the same licence as the project.
