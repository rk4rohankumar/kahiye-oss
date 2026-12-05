"use client";

import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { failureOf, safeNext } from "@/lib/auth";
import { useEffect } from "react";
import { FormError } from "./FormError";
import { useSubmit } from "./useSubmit";

export function AcceptInviteForm({ token, next }: { token: string; next?: string }) {
  useEffect(() => history.replaceState(null, "", "/invite"), []);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    const { response, error } = await browserApi().POST("/v1/auth/invitations/accept", {
      body: { token, display_name: String(data.get("display_name")).trim(), password: String(data.get("password")) },
    });
    if (response.ok) {
      window.location.assign(safeNext(next));
      return null;
    }
    const failed = failureOf(response, error);
    return failed.code === "token_invalid"
      ? { ...failed, form: "This invitation link is invalid or has expired. Ask the person who invited you to send a new one." }
      : failed;
  });
  return (
    <form ref={form} onSubmit={onSubmit} className="flex flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      <Field id="display_name" name="display_name" label="Your name" autoComplete="name" maxLength={100} required error={failure?.fields.display_name} />
      <Field
        id="password"
        name="password"
        type="password"
        label="Choose a password"
        autoComplete="new-password"
        minLength={12}
        maxLength={128}
        required
        hint="At least 12 characters."
        error={failure?.fields.password}
      />
      <Button type="submit" disabled={pending}>
        {pending ? "Creating account…" : "Create account"}
      </Button>
    </form>
  );
}
