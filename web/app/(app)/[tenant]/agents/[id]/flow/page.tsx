import Link from "next/link";
import { notFound } from "next/navigation";
import { PublishDialog } from "@/components/agents/PublishDialog";
import { StepEditor } from "@/components/flow/StepEditor";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Agent flow" };

export default async function AgentFlowPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const { data: agent, response } = await (await serverApi(tenantId)).GET("/v1/agents/{config_id}", { params: { path: { config_id: id } } });
  if (!agent) {
    if (response.status === 404 || response.status === 422) notFound();
    throw new Error(`GET agent returned ${response.status}`);
  }
  const flow = (agent.draft_config as { mode?: string }).mode === "flow";
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">{agent.name} flow</h1>
        <div className="flex flex-wrap items-center gap-3">
          <Link href={`/${tenant}/agents/${agent.id}`} className="text-sm text-accent underline">
            Back to agent
          </Link>
          {flow && <PublishDialog kind="agent" id={agent.id} />}
        </div>
      </div>
      {flow ? <StepEditor resource={agent} /> : <Alert>This agent is in simple mode, so it has no flow.</Alert>}
    </>
  );
}
