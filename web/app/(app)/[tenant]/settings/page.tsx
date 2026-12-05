import { GateNotice } from "@/components/contacts/GateNotice";
import { Alert } from "@/components/ui/Alert";
import { ApiKeyPanel } from "@/components/settings/ApiKeyPanel";
import { LookupIntegration } from "@/components/settings/LookupIntegration";
import { TenantSettingsForm } from "@/components/settings/TenantSettingsForm";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { gateMessage } from "@/lib/contacts";
import { can } from "@/lib/tenant";

export const metadata = { title: "Settings" };

export default async function SettingsPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const { data: view } = await api.GET("/v1/tenant/settings");
  const keysResult = can(role, "api_keys:read") ? await api.GET("/v1/api-keys") : null;
  const keys = keysResult?.data ?? null;
  const lookup = can(role, "integrations:write") ? await api.GET("/v1/integrations/lookup") : null;
  const lookupGate = lookup && gateMessage(lookup.response, lookup.error);
  const lookupMissing = lookup?.response.status === 404;
  return (
    <>
      <h1 className="text-2xl font-semibold">Settings</h1>
      {view ? <TenantSettingsForm view={view} /> : <Alert tone="error">Could not load settings. Reload to try again.</Alert>}
      {keysResult && !keys && <Alert tone="error">Could not load API keys. Reload to try again.</Alert>}
      {keys && (
        <section aria-labelledby="keys-heading" className="flex flex-col gap-4">
          <h2 id="keys-heading" className="text-lg font-semibold">
            API keys
          </h2>
          <ApiKeyPanel initial={keys} />
        </section>
      )}
      {lookup && (
        <section aria-labelledby="lookup-heading" className="flex flex-col gap-4">
          <h2 id="lookup-heading" className="text-lg font-semibold">
            Lookup integration
          </h2>
          <p className="max-w-2xl text-sm text-muted">
            Kahiye calls your endpoint with the caller&rsquo;s phone number to find who is calling, and uses the answer for routing and the
            agent&rsquo;s context. Each request is signed with the signing secret.
          </p>
          {lookupGate ? (
            <GateNotice message={lookupGate} />
          ) : lookup.data || lookupMissing ? (
            <LookupIntegration initial={lookup.data ?? null} />
          ) : (
            <Alert tone="error">Could not load the lookup integration. Reload to try again.</Alert>
          )}
        </section>
      )}
    </>
  );
}
