import { notFound } from "next/navigation";
import { PublishDialog } from "@/components/agents/PublishDialog";
import { VersionList } from "@/components/agents/VersionList";
import { PersonaForm } from "@/components/personas/PersonaForm";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "Persona" };

export default async function PersonaPage({ params }: { params: Promise<{ tenant: string; id: string }> }) {
  const { tenant, id } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const [{ data: persona, response }, { data: voices }] = await Promise.all([
    api.GET("/v1/personas/{config_id}", { params: { path: { config_id: id } } }),
    api.GET("/v1/voices"),
  ]);
  if (!persona) {
    if (response.status === 404 || response.status === 422) notFound();
    throw new Error(`GET persona returned ${response.status}`);
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">{persona.name}</h1>
        <PublishDialog kind="persona" id={persona.id} />
      </div>
      <PersonaForm mode="edit" resource={persona} voices={voices ?? null} />
      <VersionList kind="persona" id={persona.id} currentVersionId={persona.current_version_id} />
    </>
  );
}
