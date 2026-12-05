import Link from "next/link";
import { CallTable } from "@/components/ops/CallTable";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { isInvalidCursor, pageHref } from "@/lib/paging";

export const metadata = { title: "Calls" };

const DIRECTIONS = ["inbound", "outbound", "web"] as const;
const STATUSES = ["queued", "blocked", "dialing", "dialing_unknown", "routing", "answering", "in_progress", "ended", "not_connected", "failed", "rejected"];
const first = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);

export default async function CallsPage({
  params,
  searchParams,
}: {
  params: Promise<{ tenant: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { tenant } = await params;
  const query = await searchParams;
  const { tenantId } = await resolveTenant(tenant);
  const direction = DIRECTIONS.find((d) => d === first(query.direction));
  const status = STATUSES.find((s) => s === first(query.status));
  const cursor = first(query.cursor) || undefined;
  const { data, error, response } = await (await serverApi(tenantId)).GET("/v1/calls", { params: { query: { direction, status, cursor, limit: 50 } } });
  const base = `/${tenant}/calls`;
  const filters = { direction, status };
  return (
    <>
      <h1 className="text-2xl font-semibold">Calls</h1>
      <form method="get" className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="direction" className="text-sm font-medium">Direction</label>
          <select id="direction" name="direction" defaultValue={direction ?? ""} className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm">
            <option value="">All</option>
            {DIRECTIONS.map((d) => (
              <option key={d} value={d}>{d}</option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="status" className="text-sm font-medium">Status</label>
          <select id="status" name="status" defaultValue={status ?? ""} className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm">
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </div>
        <button type="submit" className="inline-flex min-h-10 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-accent-ink">
          Filter
        </button>
      </form>
      {!data ? (
        <Alert tone="error">{isInvalidCursor(response, error) ? "This page link is no longer valid. Go back to the newest calls." : "Could not load calls. Reload the page to try again."}</Alert>
      ) : data.items.length === 0 ? (
        <p className="text-sm text-muted">No calls match.</p>
      ) : (
        <CallTable calls={data.items} slug={tenant} />
      )}
      <nav aria-label="Pagination" className="flex gap-4 text-sm">
        {cursor && (
          <Link href={pageHref(base, filters)} className="text-accent underline">
            Back to newest
          </Link>
        )}
        {data?.next_cursor && (
          <Link href={pageHref(base, filters, data.next_cursor)} rel="next" className="text-accent underline">
            Older
          </Link>
        )}
      </nav>
    </>
  );
}
