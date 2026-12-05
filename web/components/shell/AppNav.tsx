import Link from "next/link";
import { can, type Permission, type Role } from "@/lib/tenant";

const SECTIONS: { label: string; path: string; permission: Permission }[] = [
  { label: "Agents", path: "agents", permission: "config:read" },
  { label: "Personas", path: "personas", permission: "config:read" },
  { label: "Routing", path: "routing", permission: "config:read" },
  { label: "Numbers", path: "numbers", permission: "config:read" },
  { label: "Calls", path: "calls", permission: "calls:read" },
  { label: "Contacts", path: "contacts", permission: "contacts:read" },
  { label: "Members", path: "members", permission: "members:read" },
  { label: "Settings", path: "settings", permission: "config:read" },
  { label: "Audit", path: "audit", permission: "audit:read" },
];

export function visibleSections(role: Role) {
  return SECTIONS.filter((s) => can(role, s.permission));
}

export function AppNav({ slug, role }: { slug: string; role: Role }) {
  return (
    <nav aria-label="Main">
      <ul className="flex flex-wrap gap-1">
        {visibleSections(role).map((s) => (
          <li key={s.path}>
            <Link href={`/${slug}/${s.path}`} className="inline-flex min-h-10 items-center rounded-md px-3 text-sm font-medium text-ink hover:bg-canvas">
              {s.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
