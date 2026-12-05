"use client";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";
import { useEffect, useState } from "react";
import { FormError } from "./FormError";
import { useSubmit } from "./useSubmit";

export function PasswordChangeForm() {
  const [done, setDone] = useState(false);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setDone(false);
    const { response, error } = await browserApi().POST("/v1/auth/password", {
      body: { current_password: String(data.get("current_password")), new_password: String(data.get("new_password")) },
    });
    if (response.ok) {
      setDone(true);
      return null;
    }
    if (response.status === 403) return { fields: { current_password: "The current password is wrong." } };
    return failureOf(response, error);
  });
  useEffect(() => {
    if (done) form.current?.reset();
  }, [done, form]);
  return (
    <form ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      <div role="status" aria-live="polite">
        {done && <Alert tone="ok">Password changed. Other devices have been signed out.</Alert>}
      </div>
      <Field
        id="current_password"
        name="current_password"
        type="password"
        label="Current password"
        autoComplete="current-password"
        required
        error={failure?.fields.current_password}
      />
      <Field
        id="new_password"
        name="new_password"
        type="password"
        label="New password"
        autoComplete="new-password"
        minLength={12}
        maxLength={128}
        required
        hint="At least 12 characters."
        error={failure?.fields.new_password}
      />
      <Button type="submit" disabled={pending}>
        {pending ? "Saving…" : "Change password"}
      </Button>
    </form>
  );
}
