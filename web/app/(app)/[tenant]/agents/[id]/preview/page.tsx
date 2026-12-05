import Link from "next/link";
import { notFound } from "next/navigation";
import { PreviewPanel } from "@/components/preview/PreviewPanel";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Preview" };

export default async function AgentPreviewPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const [{ data: agent, response }, numbers] = await Promise.all([
    api.GET("/v1/agents/{config_id}", { params: { path: { config_id: id } } }),
    api
      .GET("/v1/numbers")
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
        <h1 className="text-2xl font-semibold">{agent.name} preview</h1>
        <Link href={`/${tenant}/agents/${agent.id}`} className="text-sm text-accent underline">
          Back to agent
        </Link>
      </div>
      <PreviewPanel agentSlug={agent.slug} numbers={numbers} />
    </>
  );
}
