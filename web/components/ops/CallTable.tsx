import Link from "next/link";
import { formatCost, formatTime } from "@/components/ops/format";
import { Badge } from "@/components/ui/Badge";
import type { components } from "@/lib/api/schema";

type Call = components["schemas"]["CallSummary"];

export function CallTable({ calls, slug }: { calls: Call[]; slug: string }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line bg-surface">
      <table className="w-full text-left text-sm">
        <caption className="sr-only">Calls</caption>
        <thead>
          <tr className="border-b border-line">
            <th scope="col" className="p-3 font-medium">Requested</th>
            <th scope="col" className="p-3 font-medium">Direction</th>
            <th scope="col" className="p-3 font-medium">From</th>
            <th scope="col" className="p-3 font-medium">To</th>
            <th scope="col" className="p-3 font-medium">Status</th>
            <th scope="col" className="p-3 font-medium">Cost</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {calls.map((c) => (
            <tr key={c.id}>
              <td className="p-3">
                <Link href={`/${slug}/calls/${c.id}`} className="text-accent underline">
                  {formatTime(c.requested_at)}
                </Link>
                {c.is_test && <span className="ml-2"><Badge>Test</Badge></span>}
              </td>
              <td className="p-3">{c.direction}</td>
              <td className="p-3 font-mono">{c.from_e164 ?? "—"}</td>
              <td className="p-3 font-mono">{c.to_e164 ?? "—"}</td>
              <td className="p-3">
                {c.status}
                {c.ended_reason && <span className="block text-muted">{c.ended_reason}</span>}
              </td>
              <td className="p-3">{formatCost(c.cost_inr)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
