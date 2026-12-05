# Runbook: personal data breach

## When this applies

Use this runbook as soon as personal data that kahiye processes may have been accessed, disclosed, altered, lost or destroyed without authorisation. Examples: a recording, transcript or export reachable by someone who should not see it; a query or API response that returned another tenant's rows; a lost laptop holding a database dump; a leaked credential that was used (run the [credential-compromise runbook](credential-compromise.md) alongside this one); a breach notice from a sub-processor (spec §12.12). When in doubt, treat it as a breach: a false alarm costs one email.

Roles (spec §12.12):

- For callee data (recordings, transcripts, call events, contacts, phone numbers, memory), the tenant is the Data Fiduciary and kahiye is its Data Processor. The tenant owes the notices to the affected people and to the Data Protection Board of India (DPDP Act section 8(6), DPDP Rules rule 7). kahiye's duty is to notify the tenant immediately and give it everything it needs to meet those duties on time.
- For kahiye's own account data (dashboard users), kahiye is the Data Fiduciary and sends the notices in sections 4 and 5 itself.

The clocks:

| Step | Who | Deadline |
|---|---|---|
| Notify the tenant | kahiye | immediately, as soon as a breach is likely |
| Notice to affected people | the tenant (kahiye drafts) | without delay |
| Detailed report to the Board | the tenant (kahiye drafts) | within 72 hours of the tenant becoming aware |
| CERT-In report | kahiye, for its own systems | within 6 hours of noticing |

## 1. Detect and record

Open an incident record (a private document or ticket, never a public channel) the moment a breach is suspected. Write every time in IST. Record:

- when and how it was discovered, and by whom;
- what is affected: environments, tenants, categories of data and the approximate number of people;
- the evidence, captured before anything is changed:
  - the affected call ids, contact ids and tenant ids;
  - the `audit_log` rows for the actors and objects involved, once that table exists (sub-project 4);
  - CloudWatch Logs Insights queries over the api, engine and worker log groups for the window, saved with their exact text, for example `fields @timestamp, event, tenant_id, call_id | filter tenant_id = "<tenant id>" | sort @timestamp asc`;
  - S3 server access logs and CloudTrail events for the buckets involved (`kahiye-{env}-recordings`, `kahiye-{env}-exports`, `kahiye-{env}-audio-cache`, `kahiye-{env}-fallback`) and for KMS `Decrypt` calls;
  - database facts as ids and counts, never copies of personal data.

Refer to people by id in the record. Do not paste personal data into it.

## 2. Contain

Stop the exposure before cleaning up:

- revoke the credential, link or key involved (credential-compromise runbook, section 5);
- close the path: take the endpoint offline, pause the tenant's outbound calling, disable the integration or webhook, or stop the affected role;
- remove objects that should not be reachable, after recording their keys in the incident record;
- preserve evidence: do not restore backups over affected rows or delete logs until section 1 is complete.

## 3. Notify the tenant immediately

Notify every affected tenant immediately once a breach is likely. Do not wait for the investigation to finish. Use the tenant's registered security or privacy contact, by email and by phone, and record the time of each contact. Send updates as facts change. Attach the notice and report drafts from sections 4 and 5, filled in as far as kahiye knows.

```text
Subject: [Security incident] Personal data breach affecting [tenant name] on kahiye

We are notifying you, as your data processor, of a personal data breach that we discovered on [date/time discovered, IST].

What happened: [short description of the incident].
Data involved: [categories of data], relating to about [number of people] people, between [start date/time] and [end date/time].
What we have done so far: [containment steps and their times].
What we need from you: please confirm receipt, and tell us who will send the notices to the affected people and the report to the Data Protection Board of India.

Attached are a draft notice for the affected people and a draft Board report, filled in with what we know now. The detailed Board report is due within 72 hours of your becoming aware of this breach. We will send updates at [update times] and whenever the facts change.

Contact: [name], [phone], [email], available [hours].
```

## 4. Tenant notice template (affected people, without delay)

The Data Fiduciary sends this to each affected person without delay, in plain language, through the person's account or registered contact channel (DPDP Rules rule 7(1)). kahiye fills in what it knows and hands the draft to the tenant.

```text
Subject: Important: an incident affecting your personal data held by [tenant name]

On [date/time discovered], we learned that [description: what happened, how far it went, when and where].

What this means for you: [likely consequences for the person].

What we have done: [measures taken and being taken to limit the harm].

What you can do: [safety steps the person can take, for example being wary of calls claiming to be from us that ask for [type of information]].

Questions: contact [name or role] at [phone] or [email]. They can answer on behalf of [tenant name].
```

## 5. Board report template (within 72 hours)

The Data Fiduciary sends an initial description to the Data Protection Board of India without delay, and this detailed report within 72 hours of becoming aware of the breach, or within a longer period if the Board allows it (DPDP Rules rule 7(2)). kahiye drafts it from the incident record.

```text
Personal data breach report
Data Fiduciary: [tenant name], [registered address]
Contact: [name], [phone], [email]
Data Processor: kahiye ([platform operator legal name])

1. Description: [nature and extent of the breach], [date/time it occurred], [date/time discovered], [where it occurred: system, environment, region].
2. Personal data and people affected: [categories of data], about [number of people] people.
3. Events and circumstances: [broad facts, the sequence of events and the reasons that led to the breach].
4. Likely impact: [likely impact on the affected people].
5. Mitigation: [measures implemented, with times] and [measures proposed].
6. Person responsible: [findings about who caused the breach, if known].
7. Preventing recurrence: [remedial measures].
8. Notices to affected people: [how many were notified, when, and through which channel].
```

## 6. CERT-In report (within 6 hours)

The CERT-In Directions of 28 April 2022 (Information Technology Act section 70B(6)) require a report of data breaches, data leaks and unauthorised access to IT systems or data within 6 hours of noticing the incident or being told of it. This duty falls on kahiye as the operator of the affected systems, separately from the tenant's DPDP duties, and it applies even while the investigation is still running.

- Report through the incident-reporting channels published on cert-in.org.in (email, phone or the online form), using CERT-In's incident reporting form.
- Include: the time the incident was noticed, the systems affected (AWS ap-south-1 and the kahiye services involved), the type of incident, what is known about the cause, and the containment steps taken.
- Record the time sent and any reference number in the incident record.
- The Directions also require logs to be kept in India for 180 days. CloudWatch logs are kept for 365 days in ap-south-1 (spec §12.11), so keep them in place and export the relevant window if CERT-In asks for it.

## 7. Close out

- Write the root cause and the fix, with a test or guard that would have caught the problem.
- Confirm the tenant has everything it needs, and record when the notices and the Board report were sent.
- Keep the incident record, the notices and their times with the compliance records for at least 2 years.
- Update this runbook with anything that slowed the response. Review it at least once a year and after every incident.
