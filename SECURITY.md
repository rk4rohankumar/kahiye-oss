# Security policy

Kahiye handles phone calls, caller data and carrier credentials for multiple tenants, so we take security reports seriously.

## Reporting a vulnerability

**Don't open a public issue, discussion or pull request for a security problem.**

Report it privately through GitHub: go to the repository's **Security** tab and click **Report a vulnerability**. If that isn't available, email rkum4r.dev@gmail.com with "Kahiye security" in the subject. Include:

- what the problem is and which component it affects (`api`, `engine`, `worker`, `web`, or a published contract);
- steps to reproduce, or a proof of concept;
- the impact as you understand it, for example cross-tenant data access, call hijacking, or credential exposure.

You will get an acknowledgement within 3 working days and an assessment within 10. We will keep you updated while we work on a fix, and credit you in the advisory unless you ask us not to.

## Scope

In scope:

- tenant isolation (row-level security, API key and session scoping);
- authentication, sessions, CSRF and invite or password-reset flows;
- carrier webhook and media-stream signature checks;
- the signed tenant contracts (lookups, tools, webhooks);
- handling of encrypted tenant credentials, recordings and transcripts.

Out of scope:

- vulnerabilities in third-party services (Plivo, Sarvam, Anthropic) themselves; report those to the vendor;
- a deployment that ignores the documented configuration, such as running with `KAHIYE_ENV=dev` in production;
- denial of service through high call or request volume, unless a single request causes disproportionate work.

## Supported versions

Kahiye is pre-1.0. Only the latest commit on `main` gets security fixes.

## Testing safely

Test against your own local deployment. Don't place calls to numbers you don't own, and don't test against anyone else's deployment without their written permission.
