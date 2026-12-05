import { redirect } from "next/navigation";
import { getMe } from "@/lib/api/server";

export const metadata = { title: "No workspace yet" };

export default async function Home() {
  const me = await getMe();
  const first = me.memberships.find((m) => m.status === "active") ?? me.memberships[0];
  if (first) redirect(`/${first.slug}/agents`);
  if (me.user.is_platform_admin) redirect("/admin/tenants");
  return (
    <main id="main" tabIndex={-1} className="mx-auto max-w-md px-4 py-24">
      <h1 className="text-2xl font-semibold">No workspace yet</h1>
      <p className="mt-2 text-muted">Your account is not a member of any workspace. Ask a workspace owner to invite you.</p>
    </main>
  );
}
