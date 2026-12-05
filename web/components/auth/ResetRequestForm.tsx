"use client";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { retryMessage } from "@/lib/auth";
import { useState } from "react";
import { FormError } from "./FormError";
import { useSubmit } from "./useSubmit";

export const RESET_SENT = "If an account exists for that email, a reset link is on its way.";

export function ResetRequestForm() {
  const [sent, setSent] = useState(false);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    const { response } = await browserApi().POST("/v1/auth/password-reset", {
      body: { email: String(data.get("email")).trim() },
    });
    if (response.status === 429) return { form: retryMessage(response), fields: {} };
    if (!response.ok) return { form: "Could not send the reset link. Try again.", fields: {} };
    setSent(true);
    return null;
  });
  if (sent)
    return (
      <div ref={(el) => el?.focus()} tabIndex={-1} className="outline-none">
        <Alert tone="ok">{RESET_SENT}</Alert>
      </div>
    );
  return (
    <form ref={form} onSubmit={onSubmit} className="flex flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      <Field id="email" name="email" type="email" label="Email" autoComplete="email" required />
      <Button type="submit" disabled={pending}>
        {pending ? "Sending…" : "Send reset link"}
      </Button>
    </form>
  );
}
