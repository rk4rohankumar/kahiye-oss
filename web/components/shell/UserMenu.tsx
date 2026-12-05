"use client";

import Link from "next/link";
import { useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";

export function UserMenu({ email }: { email: string }) {
  const [error, setError] = useState("");
  async function signOut() {
    setError("");
    try {
      const { response, error } = await browserApi().POST("/v1/auth/logout");
      if (!response.ok) {
        setError(messageOf(error));
        return;
      }
    } catch {
      setError(NETWORK_ERROR);
      return;
    }
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full navigation clears stale client state
    window.location.assign("/login");
  }
  return (
    <div className="flex items-center gap-3 text-sm">
      <Link href="/account" className="text-accent underline">
        Account<span className="sr-only"> ({email})</span>
      </Link>
      <Button variant="secondary" onClick={signOut}>
        Sign out
      </Button>
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
