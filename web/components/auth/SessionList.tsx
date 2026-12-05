"use client";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { useState } from "react";

type SessionView = components["schemas"]["SessionView"];

const when = (iso: string) => new Date(iso).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }) + " UTC";

export function SessionList({ initial }: { initial: SessionView[] }) {
  const [rows, setRows] = useState(initial);
  const [message, setMessage] = useState("");

  async function revoke(row: SessionView) {
    const { response } = await browserApi().DELETE("/v1/auth/sessions/{session_id}", { params: { path: { session_id: row.id } } });
    if (!response.ok) {
      setMessage("Could not sign that device out. Try again.");
      return;
    }
    if (row.current) {
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full navigation clears stale client state
      window.location.assign("/login");
      return;
    }
    setRows((all) => all.filter((r) => r.id !== row.id));
    setMessage("Device signed out.");
  }

  return (
    <div>
      <ul className="flex flex-col divide-y divide-line rounded-md border border-line bg-surface">
        {rows.map((row) => (
          <li key={row.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">
                {row.user_agent ?? "Unknown device"} {row.current && <Badge tone="accent">This device</Badge>}
              </p>
              <p className="text-sm text-muted">
                {row.ip ?? "Unknown address"} · signed in {when(row.created_at)} · last active {when(row.last_seen_at)}
              </p>
            </div>
            <Button variant="secondary" onClick={() => revoke(row)}>
              {row.current ? "Sign out" : "Sign out device"}
            </Button>
          </li>
        ))}
      </ul>
      <p role="status" aria-live="polite" className="mt-2 min-h-5 text-sm text-muted">
        {message}
      </p>
    </div>
  );
}
