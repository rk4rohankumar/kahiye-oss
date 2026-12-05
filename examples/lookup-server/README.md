# Example lookup server

A reference tenant endpoint for the `lookup.v1` contract (`contracts/tenant-integration.md`). It verifies
`X-Kahiye-Signature` (`t=<unix>,v1=<hex>[,v1=<hex>]`, HMAC-SHA256 over `t + "." + body`, 300 s tolerance) and answers
401 when the signature is missing, wrong or stale. It then answers from a fixed in-memory directory:

| Phone | Answer |
|---|---|
| `+919000000001` | matched: `demo-1`, "Demo One", `segment: premium` |
| `+919000000002` | shared phone: candidates `demo-2a` and `demo-2b` |
| `+919000000003` | matched `demo-3` with `routing.agent = screener` |
| `+919000000004` | matched `demo-4` with `routing.agent = no_such_agent` (an override kahiye rejects) |
| anything else | `{"found": false}` (including the reserved `+919000000099`) |

It is a standalone sample meant to be copied: it reimplements signature verification instead of importing kahiye,
on purpose (the same scheme as `examples/webhook-sink`). It passes the conformance suite in CI.

Run it and check it against the suite (dev or test only; the secret comes from your shell, never from a file here):

```bash
cd server
export LOOKUP_SIGNING_SECRET='whsec_...'   # comma-separate two during a rotation
uv run uvicorn lookup_server:app --app-dir ../examples/lookup-server --host 127.0.0.1 --port 8788
# in another shell, with KAHIYE_ENV=dev:
printf '%s\n' "$LOOKUP_SIGNING_SECRET" | uv run kahiye contract-test lookup --url http://127.0.0.1:8788/lookup --secret-stdin --local
```

`--local` skips `safe_http` for a loopback URL and is refused unless `KAHIYE_ENV` is `dev` or `test`. Real tenant
endpoints must be HTTPS and are tested without it.
