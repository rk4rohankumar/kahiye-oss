import type { components } from "@/lib/api/schema";

type Turn = components["schemas"]["TurnView"];

function at(ms: number | null): string {
  return ms === null ? "" : `${(ms / 1000).toFixed(1)} s`;
}

export function TranscriptView({ turns }: { turns: Turn[] }) {
  if (turns.length === 0) return <p className="text-sm text-muted">No turns were recorded.</p>;
  return (
    <ol className="flex flex-col gap-3">
      {turns.map((t) => (
        <li key={t.seq} className="flex flex-col gap-1 rounded-md border border-line bg-surface p-3 text-sm">
          <p className="flex flex-wrap items-center gap-2 text-muted">
            <span className="font-medium text-ink">{t.role}</span>
            {t.t_start_ms !== null && <span>{at(t.t_start_ms)}</span>}
            {t.interrupted && <span className="rounded border border-danger px-1 text-xs text-danger">interrupted</span>}
            {t.node && <span className="font-mono">{t.node}</span>}
            {t.language && <span>{t.language}</span>}
          </p>
          <p className="whitespace-pre-wrap">{t.spoken_text}</p>
        </li>
      ))}
    </ol>
  );
}
