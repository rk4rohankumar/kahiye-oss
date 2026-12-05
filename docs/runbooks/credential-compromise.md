# Runbook: credential compromise

## When this applies

Use this runbook as soon as a secret that can reach kahiye's systems, a tenant's data or the telephone network may be known to someone who should not have it. Examples: a key pasted into a chat, ticket or commit; a lost or stolen laptop; a log line that printed a secret; a sub-processor's breach notice; API calls, phone calls or SMS that nobody on the team made.

Regulation 22(1)(a) of the TCCCPR 2018, as amended in 2026, requires a Sender whose credentials are compromised to act on three clocks, counted in Indian business days from the day of discovery:

| Step | Deadline |
|---|---|
| Rotate the compromised credentials | within 3 business days |
| File a police complaint | within 3 business days |
| Review headers and templates | within 10 business days |

Under `telemarketer_mode = tenant_is_tm` the tenant is the Sender for its own traffic. When a tenant's credentials are involved, tell the tenant at once. kahiye rotates what it holds and gives the tenant the facts for its own complaint and review. If personal data may have been accessed, run the [breach runbook](breach.md) alongside this one.

## 1. Contain

- Open an incident record as in breach runbook section 1. Record the time of discovery (IST), what leaked, where it was exposed and who could have seen it.
- Disable the credential at once when that does not take the platform down (revoke a tenant API key, remove a key from the provider's console). Otherwise rotate it first (section 5).
- Look for misuse over the exposure window:
  - CloudWatch Logs Insights over the api, engine and worker log groups;
  - Plivo call and message logs for calls or SMS that the platform did not place;
  - AWS CloudTrail for unexpected KMS, S3, SSM and IAM activity;
  - the provider dashboards (Sarvam, Anthropic, Deepgram, ElevenLabs) for unexpected usage.

## 2. Rotate within 3 business days

Rotate every compromised credential within 3 business days of discovery. Also rotate anything stored next to it, such as the other parameters in the same SSM scope or the other values in the same `.env` file. Section 5 has the steps for each credential. Record each rotation and its time in the incident record.

## 3. Police complaint within 3 business days

File a complaint about the compromise within 3 business days, through the National Cyber Crime Reporting Portal (cybercrime.gov.in) or at the cyber cell of the local police. Include what was compromised, when it was discovered, the evidence of misuse found in section 1, and the steps already taken. Keep the acknowledgement number in the incident record. When the credential belongs to a tenant that is the Sender, the tenant files its own complaint, and kahiye gives it these facts on the same day.

## 4. Review headers and templates within 10 business days

Within 10 business days, review everything that could send messages or place calls in the affected Sender's name, and remove or deactivate anything the Sender did not make or no longer needs:

- the DLT portal: headers (sender ids), content templates and consent templates;
- kahiye: the `dlt_template_id` of every `send_link_templates` entry in published agent versions, the `a2p_declarations` rows, and the `phone_numbers` rows of the tenant's carrier accounts;
- the Plivo console: numbers, Applications (every `answer_url` and `hangup_url` must point at the environment's voice host) and recent outbound call and message logs.

Record the findings and the changes made.

## 5. Per-credential rotation steps

Platform secrets live in AWS SSM Parameter Store under `/kahiye/{env}/{scope}/{NAME}`, and `render-env.sh` writes them into each role's environment file (spec §12.4). Changing a parameter takes effect when the role restarts, and engine restarts drain calls first (spec §4.6.5). In dev the same values live in `server/.env`. The deployed-environment steps (SSM, `render-env.sh`, `deploy.sh` and `kahiye seed-ops`) apply from the first deploy in sub-project 4; until then only the dev steps apply. Generate a new 32-byte key with `python3 -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"`.

### Plivo auth token

A tenant's Plivo auth id and token are a tenant carrier secret: a `secrets` row encrypted with the platform KMS key under the encryption context `{tenant_id, secret_id}`, referenced by the tenant's `carrier_accounts` row.

1. In the Plivo console, generate a new auth token for the account or subaccount. The old token stops working.
2. Re-run the registration that created the carrier account so the encrypted `secrets` row is replaced and the Application URLs are pushed again: in dev, put the new token in `KAHIYE_PLIVO_AUTH_TOKEN` in `server/.env` and run `make db`, which runs `kahiye seed-dev --number <DEV_NUMBER>` with the number from the repository-root `.env`; for the ops tenant, run `kahiye seed-ops` with the new token.
3. Restart the api, engine and worker roles, because each process caches decrypted tenant secrets for 5 minutes (spec §12.4) and all three use the token: the engine to check webhook signatures, the worker to place calls and send SMS, and the api to push Application URLs from the numbers page.
4. Place one inbound and one outbound test call.

### Provider API keys

These are `KAHIYE_SARVAM_API_KEY`, `KAHIYE_ANTHROPIC_API_KEY`, `KAHIYE_DEEPGRAM_API_KEY` and `KAHIYE_ELEVENLABS_API_KEY`.

1. Create a new key in the provider's console.
2. Write it as a SecureString to every SSM scope that holds it, for example `/kahiye/prod/engine/KAHIYE_SARVAM_API_KEY` and `/kahiye/prod/worker/KAHIYE_SARVAM_API_KEY`.
3. Restart the engine and worker roles.
4. Revoke the old key in the provider's console once a test call succeeds.

### Database role passwords

The `app_rw`, `app_auth` and `app_owner` passwords are part of `KAHIYE_DATABASE_URL`, `KAHIYE_AUTH_DATABASE_URL` and `KAHIYE_MIGRATE_DATABASE_URL`. The `ops_ro` password is in `/kahiye/{env}/ops/OPS_RO_PASSWORD`.

1. Choose new passwords and write the new DSN values to every SSM scope that holds them (`api`, `engine`, `worker` and `migrate`).
2. Run `kahiye bootstrap-db` with the new DSNs. It resets each role's password to the one in its DSN, and resets `ops_ro` from `--ops-ro-password-stdin`.
3. Restart the api, engine and worker roles so their connection pools reconnect with the new passwords.
4. If the RDS master password leaked, rotate it in AWS Secrets Manager as well.

### Token keys

`KAHIYE_TOKEN_KEY_{kid}` sign the call tokens in media, callback, test and play URLs (spec §6.4). During a rotation two keys are active.

1. Add `KAHIYE_TOKEN_KEY_{new kid}` in the `shared` SSM scope and restart the api, engine and worker roles, so every role can verify tokens signed with the new key.
2. Set `KAHIYE_TOKEN_ACTIVE_KID` to the new kid and restart the roles again. New tokens are now signed with the new key.
3. Remove the old kid after 1 hour, once every token signed with it has expired. Callback tokens live for the ring timeout (30 s) plus the call's time limit (`max_duration_s` + 60 s) plus 15 minutes, so 1 hour covers every agent whose `max_duration_s` is at most 43 minutes; wait longer if any agent allows longer calls. If the old key is known to be in someone else's hands, remove it at once instead, and accept that calls in progress lose their callbacks.

### Phone-HMAC key

`KAHIYE_PHONE_HMAC_KEY` keys the phone-number HMACs stored in `dnc_entries`, `platform_dnc` and the compliance snapshots of erased contacts. Rotating it without re-keying those rows would silently stop DNC matching, so people who opted out would be called again. Do not rotate it ad hoc:

1. Escalate to the platform owner.
2. Treat the leak as a possible personal data breach. With the key, the stored HMACs can be matched against every possible phone number, so run the breach runbook.
3. Plan the rotation as one migration that re-keys every stored HMAC in the same change. Erased contacts keep only their HMAC, so the migration needs a decision on how those rows are matched afterwards.

### CSRF key

`KAHIYE_CSRF_KEY` is read only by the api (the `api` SSM scope).

1. Generate a new key, write it to the `api` scope and restart the api.
2. Outstanding CSRF tokens stop working, so users reload the page. Sessions are random tokens stored hashed and do not depend on this key, so revoke sessions separately if they may be affected too.

### Tenant API keys

Tenant API keys look like `kh_live_<prefix>_<secret>` in prod and `kh_test_<prefix>_<secret>` elsewhere. The prefix is the 12 hex characters after `kh_live_` or `kh_test_`.

1. Revoke the key with `kahiye api-keys revoke --prefix <prefix>`. Revocation takes effect at once.
2. Issue a replacement with `kahiye api-keys create --tenant <slug> --name <name> --scopes <list>`. The token is printed once. Hand it to the tenant over a secure channel.

### KMS key

The platform KMS key (`KAHIYE_KMS_KEY_ID`, and `KAHIYE_S3_SSE_KMS_KEY_ID` when it differs) encrypts tenant secrets, SSM SecureString parameters and S3 objects. Its key material never leaves KMS, so a compromise means that someone who should not can call it, through leaked IAM credentials or a key policy that is too broad.

1. Revoke the IAM credentials involved and tighten the key policy. CloudTrail shows who called `Decrypt` and when.
2. If the key itself must be replaced: create a new key, point `KAHIYE_KMS_KEY_ID` and `KAHIYE_S3_SSE_KMS_KEY_ID` at it, re-encrypt every tenant `secrets` row under the new key with the same encryption context, and re-save the SSM SecureString parameters with the new key.
3. Keep the old key enabled until nothing needs it, because S3 objects encrypted under it stay readable only while it exists. Then schedule its deletion, which takes at least 7 days.

### GHCR read token

The GHCR read token lets `deploy.sh` pull images. It is in the `shared` SSM scope and is never given to containers.

1. Revoke the token in GitHub.
2. Create a new token with only `read:packages`, and write it to the `shared` scope.
3. Run one deploy to confirm that image pulls work.

## 6. Record and close

- The incident record holds the discovery time, each rotation and its time, the police complaint acknowledgement number, the header and template review findings, and every message to tenants.
- Check that each of the three clocks was met. If one was missed, record why.
- Keep the record with the compliance records for at least 2 years.
- Update this runbook with anything that slowed the response.
