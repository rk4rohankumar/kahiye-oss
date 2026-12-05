import type { ReactNode } from "react";
import { AppNav } from "@/components/shell/AppNav";
import { TenantProvider } from "@/components/shell/TenantContext";
import { TenantSwitcher, type SwitcherEntry } from "@/components/shell/TenantSwitcher";
import { UserMenu } from "@/components/shell/UserMenu";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";

export default async function TenantLayout({ children, params }: { children: ReactNode; params: Promise<{ tenant: string }> }) {
  const { tenant: slug } = await params;
  const { me, tenantId, role, status } = await resolveTenant(slug);
  const entries: SwitcherEntry[] = me.memberships.map((m) => ({ slug: m.slug, status: m.status }));
  const value = { tenantId, slug, role, status };
  return (
    <TenantProvider value={value}>
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line bg-surface px-4 py-2">
        <TenantSwitcher current={slug} entries={entries} />
        <AppNav slug={slug} role={value.role} />
        <UserMenu email={me.user.email} />
      </header>
      {value.status !== "active" && (
        <div className="mx-auto max-w-5xl px-4 pt-4">
          <Alert tone="info">
            {value.status === "frozen"
              ? "This workspace is frozen and read-only. Changes are disabled."
              : "This workspace is suspended."}
          </Alert>
        </div>
      )}
      <main id="main" tabIndex={-1} className="mx-auto flex max-w-5xl flex-col gap-8 px-4 py-8">
        {children}
      </main>
    </TenantProvider>
  );
}
