"use client";

import { useRouter } from "next/navigation";

export type SwitcherEntry = { slug: string; status: string };

export function TenantSwitcher({ current, entries }: { current: string; entries: SwitcherEntry[] }) {
  const router = useRouter();
  const options = entries.some((e) => e.slug === current) ? entries : [...entries, { slug: current, status: "active" }];
  return (
    <div className="flex items-center gap-2">
      <label htmlFor="workspace" className="text-sm font-medium">
        Workspace
      </label>
      <select
        id="workspace"
        value={current}
        onChange={(event) => router.push(`/${event.target.value}/agents`)}
        className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm"
      >
        {options.map((e) => (
          <option key={e.slug} value={e.slug}>
            {e.status === "active" ? e.slug : `${e.slug} (${e.status})`}
          </option>
        ))}
      </select>
    </div>
  );
}
