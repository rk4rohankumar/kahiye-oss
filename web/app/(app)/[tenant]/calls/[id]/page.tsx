import Link from "next/link";
import { notFound } from "next/navigation";
import { formatCost, formatSeconds, formatTime } from "@/components/ops/format";
import { SensitivePanel } from "@/components/ops/SensitivePanel";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Call" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted">{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export default async function CallPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  if (!UUID.test(id)) notFound();
  const { data: call, response } = await (await serverApi(tenantId)).GET("/v1/calls/{call_id}", { params: { path: { call_id: id } } });
  if (response.status === 404) notFound();
  if (!call) {
    return (
      <>
        <h1 className="text-2xl font-semibold">Call</h1>
        <Alert tone="error">Could not load this call. Reload the page to try again.</Alert>
      </>
    );
  }
  const latency = call.latency ? Object.entries(call.latency) : [];
  return (
    <>
      <p className="text-sm">
        <Link href={`/${tenant}/calls`} className="text-accent underline">All calls</Link>
      </p>
      <h1 className="text-2xl font-semibold">Call {call.id.slice(0, 8)}</h1>
      <section aria-labelledby="meta-heading" className="flex flex-col gap-3">
        <h2 id="meta-heading" className="text-lg font-semibold">Details</h2>
        <Facts
          rows={[
            ["Direction", call.direction],
            ["Status", call.status],
            ["Ended reason", call.ended_reason ?? "—"],
            ["From", <span key="f" className="font-mono">{call.from_e164 ?? "—"}</span>],
            ["To", <span key="t" className="font-mono">{call.to_e164 ?? "—"}</span>],
            ["Requested", formatTime(call.requested_at)],
            ["Answered", formatTime(call.answered_at)],
            ["Ended", formatTime(call.ended_at)],
            ["Billable time", formatSeconds(call.billable_seconds)],
            ["Cost", formatCost(call.cost_inr)],
            ["Test call", call.is_test ? "Yes" : "No"],
          ]}
        />
      </section>
      <section aria-labelledby="latency-heading" className="flex flex-col gap-3">
        <h2 id="latency-heading" className="text-lg font-semibold">Latency</h2>
        {latency.length ? <Facts rows={latency.map(([k, v]) => [k, typeof v === "object" ? JSON.stringify(v) : String(v)])} /> : <p className="text-sm text-muted">No latency data.</p>}
      </section>
      <section aria-labelledby="hooks-heading" className="flex flex-col gap-3">
        <h2 id="hooks-heading" className="text-lg font-semibold">Webhook deliveries</h2>
        {call.webhook_deliveries.length === 0 ? (
          <p className="text-sm text-muted">None.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm">
            {call.webhook_deliveries.map((w, i) => (
              <li key={`${i}-${w.event_type}-${w.attempt}`}>
                <span className="font-mono">{w.event_type}</span> — {w.status}, attempt {w.attempt}
                {w.last_status_code !== null && `, HTTP ${w.last_status_code}`}
              </li>
            ))}
          </ul>
        )}
      </section>
      <SensitivePanel callId={call.id} recordingStatus={call.recording_status} />
    </>
  );
}
