import Link from "next/link";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { can } from "@/lib/tenant";

export const metadata = { title: "Personas" };

export default async function PersonasPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role, status } = await resolveTenant(tenant);
  const { data: personas } = await (await serverApi(tenantId)).GET("/v1/personas");
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Personas</h1>
        {can(role, "config:write") && status === "active" && (
          <Link href={`/${tenant}/personas/new`} className="inline-flex min-h-10 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-accent-ink">
            New persona
          </Link>
        )}
      </div>
      {!personas ? (
        <Alert tone="error">Could not load personas. Reload the page to try again.</Alert>
      ) : personas.length === 0 ? (
        <p className="text-sm text-muted">No personas yet.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {personas.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface px-4 py-3">
              <Link href={`/${tenant}/personas/${p.id}`} className="font-medium text-accent underline">
                {p.name}
              </Link>
              <span className="text-sm text-muted">{p.slug}</span>
              {p.current_version_no === null ? <Badge>Unpublished</Badge> : <Badge tone="ok">Version {p.current_version_no}</Badge>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
