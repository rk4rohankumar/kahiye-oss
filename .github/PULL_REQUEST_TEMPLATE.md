## What and why

<!-- What this changes and why. Link the issue: "Closes #123". -->

## How I tested it

<!-- Tests added or changed, and any manual testing. For call-path changes: browser call, real phone call, or tests only? -->

## Checklist

- [ ] `make lint` and `make test` pass (and `make web-test` for web changes)
- [ ] Ran `make gen` and committed the result, if I changed an API route, schema or contract
- [ ] New tenant-owned tables have row-level security policies and an isolation test
- [ ] No secrets, real phone numbers, call data, or customer or private hostnames in the diff or commit history
- [ ] Docs and runbooks updated, if setup or behaviour changed
