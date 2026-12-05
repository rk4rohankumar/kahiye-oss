import type { components } from "@/lib/api/schema";
import permissions from "@/lib/permissions.json";

export type Me = components["schemas"]["Me"];
export type Membership = components["schemas"]["MembershipView"];
export type Role = keyof typeof permissions;
export type Permission = (typeof permissions)[Role][number];

export function membershipFor(me: Me, slug: string): Membership | null {
  return me.memberships.find((m) => m.slug === slug) ?? null;
}

export function can(role: Role, permission: Permission): boolean {
  return (permissions[role] as readonly string[]).includes(permission);
}
