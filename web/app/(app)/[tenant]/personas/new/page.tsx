import { PersonaForm } from "@/components/personas/PersonaForm";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";

export const metadata = { title: "New persona" };

export default async function NewPersonaPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId } = await resolveTenant(tenant);
  const { data: voices } = await (await serverApi(tenantId)).GET("/v1/voices");
  return (
    <>
      <h1 className="text-2xl font-semibold">New persona</h1>
      <PersonaForm mode="create" voices={voices ?? null} />
    </>
  );
}
