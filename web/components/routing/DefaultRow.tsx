"use client";

import { choicesFor, IssueBadges, type Choice } from "@/components/routing/RuleCard";
import { Select } from "@/components/ui/Select";
import type { RuleIssue } from "@/lib/routing";

type Props = { agentId: string; agents: Choice[]; writable: boolean; error?: string; issues: RuleIssue[]; onChange: (agentId: string) => void };

/** The mandatory last row: calls no rule matches go to the default agent. It cannot be moved, dragged or removed. */
export function DefaultRow({ agentId, agents, writable, error, issues, onChange }: Props) {
  return (
    <section aria-label="Everyone else" className="flex flex-col gap-3 rounded-md border border-edge bg-surface p-4">
      <h3 className="text-base font-semibold">Everyone else</h3>
      <p className="text-sm text-muted">Calls that no rule matches go to this agent. It needs a published version that takes inbound and outbound calls.</p>
      <IssueBadges issues={issues} />
      <div className="max-w-md">
        <Select id="routing-default-agent" label="Default agent" value={agentId} disabled={!writable} error={error} onChange={(e) => onChange(e.target.value)}>
          {choicesFor(agents, agentId).map((a) => (
            <option key={a.id} value={a.id}>
              {a.published ? a.name : `${a.name} (not published)`}
            </option>
          ))}
        </Select>
      </div>
    </section>
  );
}
