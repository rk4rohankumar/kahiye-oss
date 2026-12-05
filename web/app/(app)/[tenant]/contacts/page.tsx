import Link from "next/link";
import { notFound } from "next/navigation";
import { ContactsTable } from "@/components/contacts/ContactsTable";
import { GateNotice } from "@/components/contacts/GateNotice";
import { ImportForm } from "@/components/contacts/ImportForm";
import { Alert } from "@/components/ui/Alert";
import { formErrors, type ApiErrorBody } from "@/lib/api/errors";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { gateMessage } from "@/lib/contacts";
import { isInvalidCursor, pageHref } from "@/lib/paging";
import { can } from "@/lib/tenant";

export const metadata = { title: "Contacts" };

const first = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v)?.trim() || undefined;

function loadError(response: Response | undefined, error: unknown): string {
  if (isInvalidCursor(response, error)) return "This page link is no longer valid. Go back to the first page.";
  const phone = response?.status === 422 ? formErrors(error as ApiErrorBody)["query.phone"] : undefined;
  return phone ?? "Could not load contacts. Reload the page to try again.";
}

export default async function ContactsPage({
  params,
  searchParams,
}: {
  params: Promise<{ tenant: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { tenant } = await params;
  const query = await searchParams;
  const { tenantId, role, status } = await resolveTenant(tenant);
  if (!can(role, "contacts:read")) notFound();
  const phone = first(query.phone);
  const external_id = first(query.external_id);
  const cursor = first(query.cursor);
  const api = await serverApi(tenantId);
  const { data, error, response } = await api.GET("/v1/contacts", { params: { query: { phone, external_id, cursor } } });
  const gate = gateMessage(response, error);
  if (gate) {
    return (
      <>
        <h1 className="text-2xl font-semibold">Contacts</h1>
        <GateNotice message={gate} />
      </>
    );
  }
  const writable = can(role, "contacts:write") && status !== "frozen";
  const attributes = writable ? (await api.GET("/v1/contact-attributes")).data : undefined;
  const base = `/${tenant}/contacts`;
  const filters = { phone, external_id };
  return (
    <>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h1 className="text-2xl font-semibold">Contacts</h1>
        <Link href={`${base}/attributes`} className="text-sm text-accent underline">
          Contact attributes
        </Link>
      </div>
      <form method="get" role="search" aria-label="Contacts" className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="phone" className="text-sm font-medium">Phone</label>
          <input id="phone" name="phone" type="search" defaultValue={phone ?? ""} inputMode="tel" autoComplete="off" className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm" />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="external_id" className="text-sm font-medium">External ID</label>
          <input id="external_id" name="external_id" type="search" defaultValue={external_id ?? ""} autoComplete="off" className="min-h-10 rounded-md border border-edge bg-surface px-3 text-sm" />
        </div>
        <button type="submit" className="inline-flex min-h-10 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-accent-ink">
          Search
        </button>
      </form>
      {!data ? (
        <Alert tone="error">{loadError(response, error)}</Alert>
      ) : data.items.length === 0 ? (
        <p className="text-sm text-muted">No contacts match.</p>
      ) : (
        <ContactsTable contacts={data.items} />
      )}
      <nav aria-label="Pagination" className="flex gap-4 text-sm">
        {cursor && (
          <Link href={pageHref(base, filters)} className="text-accent underline">
            First page
          </Link>
        )}
        {data?.next_cursor && (
          <Link href={pageHref(base, filters, data.next_cursor)} rel="next" className="text-accent underline">
            Next page
          </Link>
        )}
      </nav>
      {writable && (
        <section aria-labelledby="import-heading" className="flex flex-col gap-4">
          <h2 id="import-heading" className="text-lg font-semibold">
            Import contacts
          </h2>
          <p className="text-sm text-muted">
            Rows are matched by external ID, then phone. Columns that are not contact fields or declared attributes are ignored.
          </p>
          {!attributes && (
            <Alert tone="error">Could not load the contact attributes, so the CSV template is not offered. Reload the page to try again.</Alert>
          )}
          <ImportForm attributeKeys={attributes ? attributes.map((a) => a.key) : null} />
        </section>
      )}
    </>
  );
}
