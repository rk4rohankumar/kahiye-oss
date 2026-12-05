import { DiffList } from "@/components/agents/PublishDialog";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import type { DiffEntry } from "@/lib/diff";

export type Conflict = { phase: "mismatch" | "refreshed"; theirs?: number; diff?: DiffEntry[] };

export function ConflictNotice({ conflict, onAdopt }: { conflict: Conflict | null; onAdopt: () => void }) {
  if (conflict?.phase === "refreshed") return <Alert>Revision updated. Press Save draft to replace the other changes with yours.</Alert>;
  if (conflict?.phase !== "mismatch") return null;
  return (
    <Alert tone="error">
      <p>Someone else saved a newer version of this draft, so yours was not saved. Your edits are still in the form.</p>
      {conflict.diff && (
        <div className="mt-2">
          <p className="font-medium">Their version compared with yours:</p>
          <DiffList entries={conflict.diff} />
          <p className="mt-2">
            <Button variant="secondary" onClick={onAdopt}>
              Keep my edits and overwrite theirs
            </Button>
          </p>
        </div>
      )}
    </Alert>
  );
}
