# ADR 0002: Plivo org KYC and ownership

- Status: Accepted
- Date: 2026-09-27

## Context
In India, a Plivo org must be KYC-verified before it can hold numbers. A platform that files Reseller
compliance applications on behalf of tenants needs its own org to be KYC-verified to the legal entity that
operates the platform. Tenant numbers then live in subaccounts under each tenant's own compliance
application.

## Decision
The development org is KYC-verified to the platform operator's registered business entity and is the
platform org. The org was created in the India data region. The first development number, `kahiye-dev-1`,
is shown in this repository only as the reserved placeholder `+919000000001`.

## Consequences
No separate platform org is needed. Tenant compliance applications (Reseller type) are filed from this org
once a tenant's agreements are in place. Each operator who deploys Kahiye completes their own carrier KYC.
