import Link from "next/link";
import { notFound } from "next/navigation";
import { VersionList } from "@/components/agents/VersionList";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Agent versions" };

export default async function AgentVersionsPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const { data: agent, response } = await (await serverApi(tenantId)).GET("/v1/agents/{config_id}", { params: { path: { config_id: id } } });
  if (!agent) {
    if (response.status === 404 || response.status === 422) notFound();
    throw new Error(`GET agent returned ${response.status}`);
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">{agent.name} versions</h1>
        <Link href={`/${tenant}/agents/${agent.id}`} className="text-sm text-accent underline">
          Back to agent
        </Link>
      </div>
      <VersionList kind="agent" id={agent.id} currentVersionId={agent.current_version_id} />
    </>
  );
}
