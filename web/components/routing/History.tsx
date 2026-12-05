"use client";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import type { RuleSetRevision } from "@/lib/routing";

const when = (iso: string) => `${new Date(iso).toISOString().slice(0, 16).replace("T", " ")} UTC`;

/** The last 20 replaced versions. Loading one only fills the editor; Save rules restores it with the current version. */
export function History({ history, writable, onLoad }: { history: RuleSetRevision[] | null; writable: boolean; onLoad: (rev: RuleSetRevision) => void }) {
  if (history === null) return <Alert tone="error">Could not load earlier versions. Reload the page to try again.</Alert>;
  return (
    <details className="rounded-md border border-line bg-surface p-4">
      <summary className="cursor-pointer text-sm font-semibold">Earlier versions ({history.length})</summary>
      {history.length === 0 ? (
        <p className="pt-3 text-sm text-muted">No earlier versions yet.</p>
      ) : (
        <ul className="mt-3 flex flex-col divide-y divide-line">
          {history.map((rev) => (
            <li key={rev.ruleset_version} className="flex flex-wrap items-center gap-3 py-2 text-sm">
              <span className="font-medium">Version {rev.ruleset_version}</span>
              <span className="text-muted">
                replaced {when(rev.replaced_at)} by {rev.actor_label ?? rev.actor_kind}; {rev.rules.length} {rev.rules.length === 1 ? "rule" : "rules"}
              </span>
              {writable && (
                <Button variant="secondary" className="ml-auto" aria-label={`Load into editor: version ${rev.ruleset_version}`} onClick={() => onLoad(rev)}>
                  Load into editor
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}
