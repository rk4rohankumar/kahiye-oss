import Link from "next/link";
import { notFound } from "next/navigation";
import { AttributesForm } from "@/components/contacts/AttributesForm";
import { GateNotice } from "@/components/contacts/GateNotice";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { gateMessage } from "@/lib/contacts";
import { can } from "@/lib/tenant";

export const metadata = { title: "Contact attributes" };

export default async function AttributesPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role } = await resolveTenant(tenant);
  if (!can(role, "contacts:read")) notFound();
  const { data, error, response } = await (await serverApi(tenantId)).GET("/v1/contact-attributes");
  const gate = gateMessage(response, error);
  return (
    <>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h1 className="text-2xl font-semibold">Contact attributes</h1>
        <Link href={`/${tenant}/contacts`} className="text-sm text-accent underline">
          Back to contacts
        </Link>
      </div>
      {gate ? (
        <GateNotice message={gate} />
      ) : !data ? (
        <Alert tone="error">Could not load contact attributes. Reload the page to try again.</Alert>
      ) : (
        <>
          <p className="max-w-2xl text-sm text-muted">
            Attributes are the extra columns a contact can carry. Saving replaces the whole list. &ldquo;Show to the agent&rdquo; puts the value in the
            agent&rsquo;s prompt; &ldquo;Sensitive&rdquo; gives it to the agent only after the caller&rsquo;s identity is confirmed; &ldquo;Personal
            data&rdquo; keeps it out of routing traces.
          </p>
          <AttributesForm initial={data} />
        </>
      )}
    </>
  );
}
