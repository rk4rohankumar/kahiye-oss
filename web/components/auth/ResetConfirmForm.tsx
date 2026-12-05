"use client";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";
import Link from "next/link";
import { useEffect, useState } from "react";
import { FormError } from "./FormError";
import { useSubmit } from "./useSubmit";

export function ResetConfirmForm({ token }: { token: string }) {
  const [done, setDone] = useState(false);
  useEffect(() => history.replaceState(null, "", "/reset?from=email"), []);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    const { response, error } = await browserApi().POST("/v1/auth/password-reset/confirm", {
      body: { token, new_password: String(data.get("new_password")) },
    });
    if (response.ok) {
      setDone(true);
      return null;
    }
    return failureOf(response, error);
  });
  if (done)
    return (
      <div ref={(el) => el?.focus()} tabIndex={-1} className="flex flex-col gap-4 outline-none">
        <Alert tone="ok">Your password has been changed.</Alert>
        <Link href="/login" className="text-accent underline">
          Sign in
        </Link>
      </div>
    );
  return (
    <form ref={form} onSubmit={onSubmit} className="flex flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form}>
        {failure?.code === "token_invalid" && (
          <Link href="/reset" className="underline">
            Request a new link
          </Link>
        )}
      </FormError>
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
        {pending ? "Saving…" : "Set new password"}
      </Button>
    </form>
  );
}
