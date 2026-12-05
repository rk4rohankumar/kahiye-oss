"use client";

import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { failureOf, safeNext } from "@/lib/auth";
import { FormError } from "./FormError";
import { useSubmit } from "./useSubmit";

export const INVALID_LOGIN = "Invalid email or password.";

export function LoginForm({ next }: { next?: string }) {
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    const { response, error } = await browserApi().POST("/v1/auth/login", {
      body: { email: String(data.get("email")).trim(), password: String(data.get("password")) },
    });
    if (response.ok) {
      window.location.assign(safeNext(next));
      return null;
    }
    if (response.status === 401) return { form: INVALID_LOGIN, fields: {} };
    const failed = failureOf(response, error);
    return failed.form ? failed : { form: INVALID_LOGIN, fields: {} };
  });
  return (
    <form ref={form} onSubmit={onSubmit} className="flex flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      <Field id="email" name="email" type="email" label="Email" autoComplete="username" required />
      <Field id="password" name="password" type="password" label="Password" autoComplete="current-password" required />
      <Button type="submit" disabled={pending}>
        {pending ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
