import Link from "next/link";
import { notFound } from "next/navigation";
import { AgentForm } from "@/components/agents/AgentForm";
import { AudioBadges } from "@/components/agents/AudioBadges";
import { PublishDialog } from "@/components/agents/PublishDialog";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Agent" };

export default async function AgentPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const [{ data: agent, response }, { data: personas }, audio] = await Promise.all([
    api.GET("/v1/agents/{config_id}", { params: { path: { config_id: id } } }),
    api.GET("/v1/personas"),
    api
      .GET("/v1/agents/{config_id}/audio", { params: { path: { config_id: id } } })
      .then((r) => r.data ?? null)
      .catch(() => null),
  ]);
  if (!agent) {
    if (response.status === 404 || response.status === 422) notFound();
    throw new Error(`GET agent returned ${response.status}`);
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">{agent.name}</h1>
        <div className="flex flex-wrap items-center gap-3">
          <AudioBadges rows={audio} />
          <Link href={`/${tenant}/agents/${agent.id}/versions`} className="text-sm text-accent underline">
            Versions
          </Link>
          <Link href={`/${tenant}/agents/${agent.id}/preview`} className="text-sm text-accent underline">
            Preview
          </Link>
          <PublishDialog kind="agent" id={agent.id} />
        </div>
      </div>
      <AgentForm mode="edit" resource={agent} personas={personas ?? null} />
    </>
  );
}
