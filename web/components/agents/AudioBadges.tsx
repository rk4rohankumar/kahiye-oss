import { Badge } from "@/components/ui/Badge";
import type { components } from "@/lib/api/schema";

type Row = components["schemas"]["AudioReadiness"];

export function AudioBadges({ rows }: { rows: Row[] | null }) {
  if (!rows) return <Badge>Audio status unavailable</Badge>;
  const sum = (key: "missing" | "pending" | "failed") => rows.reduce((n, r) => n + r[key], 0);
  const failed = sum("failed");
  const waiting = sum("pending") + sum("missing");
  if (failed > 0) return <Badge tone="danger">{`Audio failed (${failed})`}</Badge>;
  if (waiting > 0) return <Badge tone="accent">{`Audio pending (${waiting})`}</Badge>;
  return <Badge tone="ok">Audio ready</Badge>;
}
