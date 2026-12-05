import Link from "next/link";
import { visibleSections } from "@/components/shell/AppNav";
import { resolveTenant } from "@/lib/api/resolve";

export const metadata = { title: "Workspace" };

export default async function TenantHome({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { role } = await resolveTenant(tenant);
  return (
    <>
      <h1 className="text-2xl font-semibold">{tenant}</h1>
      <ul className="grid gap-3 sm:grid-cols-2">
        {visibleSections(role).map((s) => (
          <li key={s.path}>
            <Link href={`/${tenant}/${s.path}`} className="block rounded-md border border-line bg-surface p-4 font-medium text-accent underline">
              {s.label}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}
