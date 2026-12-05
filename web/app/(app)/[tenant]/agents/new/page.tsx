import { AgentForm } from "@/components/agents/AgentForm";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "New agent" };

export default async function NewAgentPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const { data: personas } = await (await serverApi(tenantId)).GET("/v1/personas");
  return (
    <>
      <h1 className="text-2xl font-semibold">New agent</h1>
      <AgentForm mode="create" personas={personas ?? null} />
    </>
  );
}
