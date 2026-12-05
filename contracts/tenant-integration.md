# kahiye tenant integration contract

This is the published contract between kahiye and a tenant's own systems. The machine-readable schemas live in
`contracts/schemas/`; the conformance cases live in `contracts/conformance/`.

- [Lookup API (`lookup.v1`)](#lookup-api-lookupv1)
- [HTTP tools](#http-tools): arrives with sub-project 6.
- [Webhooks](#webhooks): the full event catalogue arrives with sub-project 6.

## Signatures

Every request kahiye sends to a tenant (lookups now; tools and webhooks later) carries:

```
X-Kahiye-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(signing_secret, t + "." + raw_body)>
```

- Compute the HMAC over the exact bytes received, before parsing the JSON.
- Reject the request when `t` is more than **5 minutes** (300 s) from your clock, or when no `v1=` value matches.
- During a secret rotation kahiye sends two `v1=` values (current and previous secret); accept the request if
  either matches a secret you hold.
- Compare digests in constant time (`hmac.compare_digest` in Python).

Golden vectors: `contracts/webhooks/signature-vectors.json` holds known `(secrets, t, body, header)` tuples. Your
verifier must accept each vector's header for each listed secret (with your clock set to `t`) and reject it for any
other secret. For example, with secret `whsec_test_current`, `t = 1791619200` and body
`{"id":"evt_0123456789abcdef0123","type":"call.escalated","version":"2026-10-01"}`, the header is
`t=1791619200,v1=3fdf9f390030ec050ded9b537bf70d10c61e3e910507b38bc4c8e2d2dcc726b1`.

## Lookup API (`lookup.v1`)

Schema: `contracts/schemas/lookup.v1.json`, version `2026-10-01`. kahiye calls your lookup endpoint before a call is
answered (inbound) or dialled (outbound) to learn who the callee is and, optionally, which agent should take the call.

### Request

`POST <your integration URL>` (HTTPS only) with headers:

- `Content-Type: application/json`
- `X-Kahiye-Request-Id: req_<20 hex>`, unique per attempt (a retry gets a new id)
- `X-Kahiye-Signature` as above
- your chosen auth, if configured: `Authorization: Bearer <token>`, or one custom header

```json
{
  "version": "2026-10-01",
  "request_id": "req_0192f3a1c7b24e0f9a1d",
  "call": {
    "id": "0192f3a1-c7b2-7e0f-9a1d-5b8c2d4e6f70",
    "direction": "inbound",
    "from": "+919000000011",
    "to": "+919000000090",
    "number_id": "0192f3a1-0000-7000-8000-000000000001",
    "campaign": null,
    "is_test": false
  },
  "contact": {"phone": "+919000000011", "external_id": null, "contact_id": null}
}
```

| Field | Meaning |
|---|---|
| `call.direction` | `inbound`, `outbound` or `web` |
| `call.from`, `call.to` | E.164; on outbound calls the callee is `to` |
| `call.campaign` | `{id, name}` for campaign calls, else null |
| `contact.phone` | the callee's E.164 number (inbound: `from`; outbound: `to`) |
| `contact.external_id` | your id when kahiye already knows it (uploaded contact or outbound request) |
| `contact.contact_id` | kahiye's contact id when known |

### Responses

**200, matched:**

```json
{
  "found": true,
  "contact": {
    "external_id": "demo-1",
    "name": "Demo One",
    "first_name": "Demo",
    "language": "hi-IN",
    "timezone": "Asia/Kolkata",
    "attributes": {"segment": "premium"}
  },
  "candidates": null,
  "routing": {"agent": "checkin", "persona": "demo_voice"},
  "variables": {"next_visit_date": "2026-10-02"}
}
```

**200, shared phone** (several people answer the same number; the agent confirms who is speaking):

```json
{
  "found": true,
  "contact": null,
  "candidates": [
    {"external_id": "demo-2a", "name": "Demo Two A", "attributes": {}},
    {"external_id": "demo-2b", "name": "Demo Two B", "attributes": {}}
  ]
}
```

**Unmatched:** 200 `{"found": false}`, or 404 with any body.

| Response field | Rules |
|---|---|
| every field | optional; unknown keys are ignored |
| `contact` | a single match; `first_name` defaults to the first token of `name` |
| `candidates` | at most 3; means the phone is shared; `contact` is then ignored |
| `routing.agent`, `routing.persona` | slugs; an override applied above your routing rules, if the agent can take the call |
| `variables` | flat string, number or boolean values; at most 50 keys |

### Outcomes

Each lookup is recorded in the call's routing trace as one outcome:

| Outcome | When |
|---|---|
| `matched` | 200 with `found: true` and a `contact` (or exactly one candidate) |
| `ambiguous` | 200 with two or three `candidates` |
| `unmatched` | 200 with `found: false`, or 404 (any body) |
| `timeout` | no complete answer inside the budget |
| `error` | any other status, invalid JSON, a schema violation, a body over 32 KB, a blocked URL, 401 or 403 |
| `circuit_open` | the integration failed 5 times in 60 s; lookups are skipped for 30 s |
| `not_configured` | no lookup integration |

A 401 or 403 also emails your admins, at most once per hour. A failed lookup never rejects a call: it proceeds as
unmatched with your routing rules.

### Limits

- The response body is at most 32 768 bytes.
- Attributes are coerced to your declared contact attributes; invalid values are dropped with a trace warning.
- Undeclared attributes are used for this call only and are never stored.
- The URL must be HTTPS; kahiye resolves and pins DNS, follows no redirects and refuses private and metadata
  address ranges.

### Timeouts

- Inbound: connect 500 ms, total 1 500 ms (lower if you configured a smaller budget), no retry.
- Outbound: 5 s per attempt, 2 retries 300 ms apart after a timeout, a 5xx or a connection error; other 4xx are not
  retried.
- Preview and "Test connection": 5 s, no retry.

### Conformance

An integration is enabled only after it passes the cases in `contracts/conformance/lookup/` (kahiye ships a
byte-identical copy inside its package). Run them with `kahiye contract-test lookup --url <url> --secret-stdin` (the
signing secret on stdin) or the "Test connection" button. Each case is a JSON file:
`{"name", "description", "phone", "signature": "valid"|"invalid"|"stale"|"missing"|"tampered", "expect": {"status_in", "body": "lookup_response"|"any"|"unmatched", "max_ms"?, "max_bytes"?}}`.
`body: "lookup_response"` means a 200 body must validate as a `lookup.v1` response; a 404 is unmatched and its body
is not checked.

| Case | Phone | Signature | Expect |
|---|---|---|---|
| `signed_request_schema_valid` | `+919000000001` | valid | 200 with a valid `lookup.v1` response (found or not), or 404 |
| `unknown_phone_unmatched` | `+919000000099` | valid | 200 `found: false`, or 404 |
| `bad_signature_rejected` | `+919000000001` | wrong secret | 401 or 403 |
| `stale_timestamp_rejected` | `+919000000001` | `t` 10 minutes old | 401 or 403 |
| `missing_signature_rejected` | `+919000000001` | no `X-Kahiye-Signature` header | 401 or 403 |
| `tampered_body_rejected` | `+919000000001` | body changed after signing | 401 or 403 |
| `response_within_budget` | `+919000000001` | valid | 200 (valid response) or 404, within 1 500 ms |
| `response_under_cap` | `+919000000001` | valid | 200 (valid response) or 404, body at most 32 768 bytes |

A URL that is not HTTPS, or that resolves to a private or metadata address, is reported once and no case is sent.

**Reserved number.** `+919000000099` must always be answered as unmatched. Never put it in your directory or test
data.

**What the suite does not prove.** Passing is necessary, not sufficient:

- Only the `+919000000001` answer is schema-checked, and only for what you return for that number: the suite does
  not exercise shared phones (`candidates`), `variables`, `routing` or your other records. kahiye validates every
  live response and treats a violation as `error`.
- There is no response version field to check; kahiye ignores unknown keys, so a misspelt field passes silently.
- Latency is a single sample per case, not a percentile; a fast first answer does not guarantee the inbound budget
  under load.
- Through `kahiye contract-test` and "Test connection", the measured time includes kahiye's DNS resolution and
  address vetting, so a slow resolver counts against your 1 500 ms.

`examples/lookup-server/` is a reference implementation that passes every case.

## HTTP tools

Arrives with sub-project 6 (`tool.v1`).

## Webhooks

Signed as described under [Signatures](#signatures); the event catalogue, retries and redelivery are documented
with sub-project 6. `examples/webhook-sink/` verifies and logs deliveries.
