import Link from "next/link";
import { AudioBadges } from "@/components/agents/AudioBadges";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { resolveTenant } from "@/lib/api/resolve";
import { diffConfigs } from "@/lib/diff";
import { serverApi } from "@/lib/api/server";
import { can } from "@/lib/tenant";

async function mapLimit<T, R>(items: T[], limit: number, run: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(limit, items.length) }, async () => {
      while (next < items.length) {
        const i = next++;
        out[i] = await run(items[i]!);
      }
    }),
  );
  return out;
}

export const metadata = { title: "Agents" };

export default async function AgentsPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role, status } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const { data: agents } = await api.GET("/v1/agents");
  const extras = await mapLimit(agents ?? [], 6, async (a) => {
      const [audio, ahead] = await Promise.all([
        api
          .GET("/v1/agents/{config_id}/audio", { params: { path: { config_id: a.id } } })
          .then((r) => r.data ?? null)
          .catch(() => null),
        a.current_version_id
          ? api
              .GET("/v1/agents/{config_id}/versions/{version_id}", { params: { path: { config_id: a.id, version_id: a.current_version_id } } })
              .then((r) => (r.data ? diffConfigs(r.data.config, a.draft_config).length > 0 : false))
              .catch(() => false)
          : Promise.resolve(false),
      ]);
      return { audio, ahead };
  });
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Agents</h1>
        {can(role, "config:write") && status === "active" && (
          <Link href={`/${tenant}/agents/new`} className="inline-flex min-h-10 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-accent-ink">
            New agent
          </Link>
        )}
      </div>
      {!agents ? (
        <Alert tone="error">Could not load agents. Reload the page to try again.</Alert>
      ) : agents.length === 0 ? (
        <p className="text-sm text-muted">No agents yet.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {agents.map((a, i) => (
            <li key={a.id} className="flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface px-4 py-3">
              <Link href={`/${tenant}/agents/${a.id}`} className="font-medium text-accent underline">
                {a.name}
              </Link>
              <span className="text-sm text-muted">{a.slug}</span>
              {a.current_version_no === null ? <Badge>Unpublished</Badge> : <Badge tone="ok">Version {a.current_version_no}</Badge>}
              {extras[i]?.ahead && <Badge tone="accent">Draft ahead of published</Badge>}
              <AudioBadges rows={extras[i]?.audio ?? null} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
