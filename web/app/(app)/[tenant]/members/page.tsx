import { notFound } from "next/navigation";
import { Alert } from "@/components/ui/Alert";
import { InviteForm } from "@/components/members/InviteForm";
import { MemberTable } from "@/components/members/MemberTable";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { can } from "@/lib/tenant";

export const metadata = { title: "Members" };

export default async function MembersPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { me, tenantId, role } = await resolveTenant(tenant);
  if (!can(role, "members:read")) notFound();
  const { data } = await (await serverApi(tenantId)).GET("/v1/members");
  return (
    <>
      <h1 className="text-2xl font-semibold">Members</h1>
      {data ? <MemberTable members={data} currentUserId={me.user.id} /> : <Alert tone="error">Could not load members. Reload to try again.</Alert>}
      {can(role, "members:invite") && (
        <section aria-labelledby="invite-heading" className="flex flex-col gap-4">
          <h2 id="invite-heading" className="text-lg font-semibold">
            Invite someone
          </h2>
          <InviteForm />
        </section>
      )}
    </>
  );
}
