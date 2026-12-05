"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";

const SECTORS = ["bfsi", "utilities", "logistics", "govt", "other"] as const;

export function TenantCreateForm() {
  const router = useRouter();
  const [notice, setNotice] = useState("");
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setNotice("");
    const text = (key: string) => String(data.get(key) ?? "").trim();
    const { data: created, response, error } = await browserApi().POST("/v1/platform/tenants", {
      body: {
        slug: text("slug"),
        legal_name: text("legal_name"),
        sector: text("sector") as (typeof SECTORS)[number],
        timezone: text("timezone"),
        default_locale: text("default_locale"),
        owner_email: text("owner_email"),
      },
    });
    if (!response.ok || !created) {
      if (response.status === 409) return { fields: { slug: "That slug is taken." } };
      return failureOf(response, error);
    }
    (document.getElementById("tenant-create-form") as HTMLFormElement | null)?.reset();
    setNotice(created.email_sent ? `Workspace ${created.slug} created and the owner invited.` : `Workspace ${created.slug} created, but the invitation email failed.`);
    router.refresh();
    return null;
  });
  const err = failure?.fields ?? {};
  return (
    <form id="tenant-create-form" ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      {notice && <Alert tone="ok">{notice}</Alert>}
      <Field id="slug" name="slug" label="Slug" pattern="[a-z][a-z0-9_]*" maxLength={48} required hint="Lowercase letters, digits and underscores." error={err.slug} />
      <Field id="legal_name" name="legal_name" label="Legal name" maxLength={200} required error={err.legal_name} />
      <Select id="sector" name="sector" label="Sector" defaultValue="other" error={err.sector}>
        {SECTORS.map((s) => (
          <option key={s} value={s}>
            {s}
          </option>
        ))}
      </Select>
      <Field id="timezone" name="timezone" label="Timezone" defaultValue="Asia/Kolkata" required error={err.timezone} />
      <Field id="default_locale" name="default_locale" label="Default locale" defaultValue="en-IN" pattern="[a-z]{2,3}-[A-Z]{2}" required error={err.default_locale} />
      <Field id="owner_email" name="owner_email" type="email" label="Owner email" required error={err.owner_email} />
      <Button type="submit" disabled={pending}>
        {pending ? "Creating…" : "Create workspace"}
      </Button>
    </form>
  );
}
