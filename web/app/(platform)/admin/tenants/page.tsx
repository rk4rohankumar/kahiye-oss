import Link from "next/link";
import { notFound } from "next/navigation";
import { TenantCreateForm } from "@/components/platform/TenantCreateForm";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { getMe, serverApi } from "@/lib/api/server";

export const metadata = { title: "Workspaces" };

export default async function PlatformTenantsPage() {
  const me = await getMe();
  if (!me.user.is_platform_admin) notFound();
  const { data } = await (await serverApi()).GET("/v1/platform/tenants");
  return (
    <main id="main" tabIndex={-1} className="mx-auto flex max-w-3xl flex-col gap-10 px-4 py-10">
      <h1 className="text-2xl font-semibold">Workspaces</h1>
      {!data && <Alert tone="error">Could not load workspaces. Reload to try again.</Alert>}
      <ul className="flex flex-col divide-y divide-line rounded-md border border-line bg-surface">
        {(data ?? []).map((t) => (
          <li key={t.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
            <div>
              <Link href={`/${t.slug}`} className="font-medium text-accent underline">
                {t.slug}
              </Link>
              <p className="text-sm text-muted">{t.legal_name}</p>
            </div>
            <Badge tone={t.status === "active" ? "ok" : "danger"}>{t.status}</Badge>
          </li>
        ))}
      </ul>
      <section aria-labelledby="create-heading" className="flex flex-col gap-4">
        <h2 id="create-heading" className="text-lg font-semibold">
          Create a workspace
        </h2>
        <TenantCreateForm />
      </section>
    </main>
  );
}
