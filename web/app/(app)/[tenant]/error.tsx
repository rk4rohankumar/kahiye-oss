"use client";

import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/Button";

export default function TenantError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, [error]);
  return (
    <div role="alert" className="mx-auto flex max-w-xl flex-col gap-3 px-4 py-16">
      <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold outline-none">
        Something went wrong
      </h1>
      <p className="text-muted">This page could not be loaded. Try again, and if it keeps happening, contact an administrator.</p>
      <div>
        <Button onClick={reset}>Try again</Button>
      </div>
    </div>
  );
}
