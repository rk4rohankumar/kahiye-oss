"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";
import type { Role } from "@/lib/tenant";

const ALL: Role[] = ["owner", "admin", "editor", "analyst", "viewer"];

export function invitableRoles(role: Role): Role[] {
  return role === "owner" ? ALL : ALL.filter((r) => r !== "owner");
}

export function InviteForm() {
  const { tenantId, role, status } = useTenant();
  const router = useRouter();
  const [notice, setNotice] = useState<{ tone: "ok" | "info"; text: string } | null>(null);
  const frozen = status === "frozen";
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setNotice(null);
    const email = String(data.get("email"));
    const { data: result, response, error } = await browserApi(tenantId).POST("/v1/members", {
      body: { email, role: String(data.get("role")) as Role },
    });
    if (!response.ok || !result) return failureOf(response, error);
    (document.getElementById("invite-form") as HTMLFormElement | null)?.reset();
    setNotice(
      result.email_sent
        ? { tone: "ok", text: `Invitation sent to ${email}.` }
        : { tone: "info", text: `${email} was added, but the email could not be sent. Send the invitation again.` },
    );
    router.refresh();
    return null;
  });
  return (
    <form id="invite-form" ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
      <Field id="invite-email" name="email" type="email" label="Email" autoComplete="off" required disabled={frozen} error={failure?.fields.email} />
      <Select id="invite-role" name="role" label="Role" defaultValue="viewer" disabled={frozen} error={failure?.fields.role}>
        {invitableRoles(role).map((r) => (
          <option key={r} value={r}>
            {r}
          </option>
        ))}
      </Select>
      <Button type="submit" disabled={pending || frozen}>
        {pending ? "Sending…" : "Send invitation"}
      </Button>
    </form>
  );
}
