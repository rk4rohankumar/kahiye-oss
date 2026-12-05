import Link from "next/link";
import { notFound } from "next/navigation";
import { formatTime } from "@/components/ops/format";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { isInvalidCursor, pageHref } from "@/lib/paging";
import { can } from "@/lib/tenant";

export const metadata = { title: "Audit log" };

const first = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);

export default async function AuditPage({
  params,
  searchParams,
}: {
  params: Promise<{ tenant: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { tenant } = await params;
  const query = await searchParams;
  const { tenantId, role } = await resolveTenant(tenant);
  if (!can(role, "audit:read")) notFound();
  const action = first(query.action)?.trim().slice(0, 100) || undefined;
  const cursor = first(query.cursor) || undefined;
  const { data, error, response } = await (await serverApi(tenantId)).GET("/v1/audit", { params: { query: { action, cursor, limit: 50 } } });
  const base = `/${tenant}/audit`;
  return (
    <>
      <h1 className="text-2xl font-semibold">Audit log</h1>
      <form method="get" className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="action" className="text-sm font-medium">Action</label>
          <input id="action" name="action" defaultValue={action ?? ""} placeholder="e.g. number.register" className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm" />
        </div>
        <button type="submit" className="inline-flex min-h-10 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-accent-ink">
          Filter
        </button>
      </form>
      {!data ? (
        <Alert tone="error">{isInvalidCursor(response, error) ? "This page link is no longer valid. Go back to the newest entries." : "Could not load the audit log. Reload the page to try again."}</Alert>
      ) : data.items.length === 0 ? (
        <p className="text-sm text-muted">No entries match.</p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-line bg-surface">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Audit log</caption>
            <thead>
              <tr className="border-b border-line">
                <th scope="col" className="p-3 font-medium">When</th>
                <th scope="col" className="p-3 font-medium">Actor</th>
                <th scope="col" className="p-3 font-medium">Action</th>
                <th scope="col" className="p-3 font-medium">Resource</th>
                <th scope="col" className="p-3 font-medium">Changes</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {data.items.map((e) => (
                <tr key={e.id} className="align-top">
                  <td className="p-3">{formatTime(e.created_at)}</td>
                  <td className="p-3">
                    {e.actor_email ?? e.actor_kind}
                    {e.ip && <span className="block font-mono text-muted">{e.ip}</span>}
                  </td>
                  <td className="p-3 font-mono">{e.action}</td>
                  <td className="p-3">
                    {e.resource_type}
                    {e.resource_id && <span className="block font-mono text-muted">{e.resource_id}</span>}
                  </td>
                  <td className="p-3">
                    {e.before || e.after ? (
                      <details>
                        <summary className="cursor-pointer text-accent underline">
                          View<span className="sr-only"> changes for {e.action}</span>
                        </summary>
                        <pre className="mt-2 overflow-x-auto rounded bg-canvas p-2 font-mono text-xs">{JSON.stringify({ before: e.before, after: e.after }, null, 2)}</pre>
                      </details>
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <nav aria-label="Pagination" className="flex gap-4 text-sm">
        {cursor && (
          <Link href={pageHref(base, { action })} className="text-accent underline">
            Back to newest
          </Link>
        )}
        {data?.next_cursor && (
          <Link href={pageHref(base, { action }, data.next_cursor)} rel="next" className="text-accent underline">
            Older
          </Link>
        )}
      </nav>
    </>
  );
}
