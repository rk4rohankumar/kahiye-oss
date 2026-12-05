"use client";

import { useEffect, useRef, useState } from "react";
import type { Failure } from "@/lib/auth";

export const NETWORK_ERROR = "Could not reach the server. Try again.";

export function useSubmit(run: (data: FormData) => Promise<Failure | null>) {
  const [failure, setFailure] = useState<Failure | null>(null);
  const [pending, setPending] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const alert = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!failure) return;
    const first = form.current?.querySelector<HTMLElement>("[aria-invalid=true]");
    (first ?? alert.current)?.focus();
  }, [failure]);

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const data = new FormData(event.currentTarget);
    setPending(true);
    setFailure(null);
    try {
      setFailure(await run(data));
    } catch {
      setFailure({ form: NETWORK_ERROR, fields: {} });
    } finally {
      setPending(false);
    }
  }
  return { failure, pending, form, alert, onSubmit };
}
