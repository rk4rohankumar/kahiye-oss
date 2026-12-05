# Collaborator setup

How to run kahiye on your own Mac. There are two paths:

- **Path A, browser only:** you talk to agents from the builder over WebRTC. You need no phone number, no Plivo account and no ngrok. Start here.
- **Path B, real phone calls:** you need your own Plivo credentials and number, and your own ngrok domain.

Secrets never go in git. Use your own provider keys. If a maintainer shares a key with you, it comes through a one-time secret link (Bitwarden Send, 1Password share), never over chat or email.

## Read this first: don't take over someone else's phone number

`make db` runs `kahiye seed-dev`, which **re-points a Plivo number's Application at your machine's ngrok URL**. If you run it with someone else's Plivo credentials and number, their number stops ringing on their machine and rings on yours.

- On Path A, never run `make db`. Use the manual steps below.
- On Path B, use only your own Plivo account, or a **subaccount** or number assigned to you.

## Prerequisites (macOS)

| Tool | Version | Install |
|---|---|---|
| Homebrew | any | https://brew.sh |
| Docker runtime | Colima (or Docker Desktop) | `brew install colima docker docker-compose` |
| uv | recent | `brew install uv` |
| Node | 24 or later | `brew install node@24` (or nvm) |
| Corepack / yarn 4 | bundled with Node | `corepack enable` |
| ngrok (Path B only) | v3 | `brew install ngrok` |

Python 3.13 is installed by uv on first use. If `docker compose` isn't found after installing via brew, symlink the plugin:
`mkdir -p ~/.docker/cli-plugins && ln -sf "$(brew --prefix)/bin/docker-compose" ~/.docker/cli-plugins/docker-compose`.

## 1. Get the code

Fork the repository on GitHub if you plan to contribute, then clone your fork:

```bash
git clone https://github.com/<you>/kahiye-oss.git kahiye
cd kahiye
```

## 2. Configuration files

There are two files, both gitignored:

```bash
cp server/.env.example server/.env   # all KAHIYE_* settings
cp .env.example .env                 # compose ports and Makefile inputs only
```

In `server/.env`:

1. Generate the four 32-byte keys, running the command once per key:
   ```bash
   python3 -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"
   ```
   Paste them into `KAHIYE_TOKEN_KEY_1`, `KAHIYE_PHONE_HMAC_KEY`, `KAHIYE_CSRF_KEY` and `KAHIYE_DEV_KMS_KEY`. Always generate your own: never reuse someone else's, because they protect that person's local data.
2. Set `KAHIYE_ANTHROPIC_API_KEY` and `KAHIYE_SARVAM_API_KEY` to your own keys. Ideally these are separate, revocable keys created just for local development, with a spend limit.
3. Leave `KAHIYE_ENV=dev` and `KAHIYE_PROVIDER_MODE=live` as they are.
4. On Path A, set `KAHIYE_VOICE_BASE_URL` to any placeholder https host, for example `https://localhost.invalid`. Locally, browser test calls connect straight to `127.0.0.1` and never use this value. On Path B it is your ngrok domain (step 6).
5. Leave `KAHIYE_PLIVO_AUTH_ID` and `KAHIYE_PLIVO_AUTH_TOKEN` empty on Path A.

In the repository-root `.env`, the defaults in `.env.example` are fine for the ports. Leave `DEV_NUMBER`, `DEV_FALLBACK_E164`, `NGROK_AUTHTOKEN` and `DEV_API_KEY` empty on Path A.

## 3. Install dependencies

```bash
colima start
(cd server && uv sync)
yarn --cwd web install
```

## 4. Database and storage (Path A: manual, no seed-dev)

```bash
docker compose -f compose.dev.yml up -d --wait
(cd server && uv run kahiye bootstrap-db)
(cd server && uv run kahiye migrate)
```

## 5. Run it

Run these in two terminals:

```bash
# terminal 1: api (8000), engine (8101), worker
uv run --project server honcho -e /dev/null -f Procfile.dev start api engine worker

# terminal 2: the web app on port 3000; it must be 3000, sign-in and test calls only accept that origin
PORT=3000 yarn --cwd web dev
```

Then make yourself a platform admin, which prints an invite link once:

```bash
(cd server && uv run kahiye platform-admin grant --email you@example.com)
```

Open the link, set a password and sign in at http://localhost:3000. As platform admin:

1. Create a tenant from the platform tenants page.
2. Create a persona and an agent, then **Publish**.
3. Open the agent and click **Test call**, allowing the microphone.

Locally, outgoing emails (invites, password resets) are printed in terminal 1 instead of being sent, so look there for links.

## 6. Path B: real phone calls (optional)

Only with Plivo credentials and a number that are yours (your own Plivo India account, or a subaccount assigned to you):

1. Create an ngrok account, reserve a free dev domain, and put the authtoken in the root `.env` as `NGROK_AUTHTOKEN`.
2. In `server/.env`, set `KAHIYE_VOICE_BASE_URL=https://<your-domain>.ngrok-free.dev`, plus `KAHIYE_PLIVO_AUTH_ID` and `KAHIYE_PLIVO_AUTH_TOKEN` for **your** subaccount.
3. In the root `.env`, set `DEV_NUMBER` to **your** Plivo number and `DEV_FALLBACK_E164` to a phone you control, both in E.164.
4. Run `make db`. It re-points **your** number at **your** ngrok domain and prints a dev API key; put that in `DEV_API_KEY`.
5. Run `make tunnel` in its own terminal, then `make dev`.
6. For an inbound call, dial your number. For an outbound call, run `make call TO=+91XXXXXXXXXX`.

Outbound calls in India need the number's A2P declaration on record. Only dial phones you own or people who have agreed to the call.

## Tests

```bash
make test        # server suite, about 25 min, uses its own testcontainers
make lint
make web-test    # typecheck, lint, vitest
make web-e2e     # Playwright on an isolated compose project (kahiye-pw-*)
```

The test suites never touch your dev database, never call real providers, and never make real HTTP requests.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `relation "app.users" does not exist` | Run `(cd server && uv run kahiye migrate)`. |
| Web app came up on port 5300, and sign-in or test calls fail | You started `web` through honcho. Run it separately with `PORT=3000`. |
| `make tunnel` reports "not authenticated" | Put `NGROK_AUTHTOKEN` in the root `.env`, or run `ngrok config add-authtoken`. |
| Settings refuse to boot with an unknown `KAHIYE_*` name | Only names from `server/.env.example` are allowed, so remove the stray line. |
| The agent hears nothing on phone calls | Check your network first with `networkQuality -s`. Packet loss starves the media stream. |
| `colima is not running` | Run `colima start`. |

## When you're done

Revoke the development keys you created. If a maintainer shared keys with you, tell them so they can rotate them.
