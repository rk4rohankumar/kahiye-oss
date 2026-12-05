# Webhook sink

A local sandbox for kahiye's signed webhooks (`call.escalated` in sub-project 3). It verifies `X-Kahiye-Signature`
(`t=<unix>,v1=<hex>[,v1=<hex>]`, HMAC-SHA256 over `t + "." + body`, 300 s tolerance), answers 200 for a valid
signature and 401 otherwise, and prints one JSON line per delivery:
`event_id`, `type`, `attempt` (`first` or `duplicate`), `received_at`, `occurred_at`, `lag_ms`, `verified`.

Run it on the Mac (owner steps; the secret comes from your shell, never from a file in this repository):

```bash
cd server
export SINK_SIGNING_SECRET='whsec_...'   # the value seed-dev printed once; comma-separate two during a rotation
uv run uvicorn webhook_sink:app --app-dir ../examples/webhook-sink --host 127.0.0.1 --port 8787
```

Expose it to the worker through a second ngrok endpoint (or a `/sink` path rule on the assigned domain), then
point the demo tenant at it:

```bash
cd server
uv run kahiye seed-dev --number "$DEV_NUMBER" --webhook-url https://<your-sink-host>/sink
```

The first time, seed-dev prints `webhook signing secret (shown once): whsec_...`. `--new-webhook-secret` rotates
it; the previous secret stays valid as the second signature until the next rotation.
