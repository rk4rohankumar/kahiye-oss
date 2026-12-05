import { formatTime } from "@/components/ops/format";
import type { components } from "@/lib/api/schema";

type Event = components["schemas"]["EventView"];

export function EventTimeline({ events }: { events: Event[] }) {
  if (events.length === 0) return <p className="text-sm text-muted">No events were recorded.</p>;
  return (
    <ol className="flex flex-col gap-2">
      {events.map((e) => (
        <li key={e.seq} className="rounded-md border border-line bg-surface px-3 py-2 text-sm">
          <details>
            <summary className="flex cursor-pointer flex-wrap gap-3">
              <span className="font-mono">{e.type}</span>
              <span className="text-muted">#{e.seq}</span>
              <span className="text-muted">{formatTime(e.created_at)}</span>
            </summary>
            <pre className="mt-2 overflow-x-auto rounded bg-canvas p-2 font-mono text-xs">{JSON.stringify(e.payload, null, 2)}</pre>
          </details>
        </li>
      ))}
    </ol>
  );
}
