import { notFound } from "next/navigation";
import { cache } from "react";
import { getMe, serverApi } from "@/lib/api/server";
import { membershipFor, type Me, type Role } from "@/lib/tenant";

export type Resolved = { me: Me; tenantId: string; slug: string; role: Role; status: string };

/** A platform admin acts as an owner in every tenant, matching the server's principal. */
export const resolveTenant = cache(async (slug: string): Promise<Resolved> => {
  const me = await getMe();
  const membership = membershipFor(me, slug);
  const admin = me.user.is_platform_admin;
  if (membership) {
    const role = admin ? "owner" : (membership.role as Role);
    return { me, tenantId: membership.tenant_id, slug, role, status: membership.status };
  }
  if (!admin) notFound();
  const { data } = await (await serverApi()).GET("/v1/platform/tenants");
  const found = data?.find((t) => t.slug === slug);
  if (!found) notFound();
  return { me, tenantId: found.id, slug, role: "owner", status: found.status };
});
