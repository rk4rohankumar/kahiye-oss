import { NumberForm } from "@/components/ops/NumberForm";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { can } from "@/lib/tenant";

export const metadata = { title: "Numbers" };

export default async function NumbersPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const [numbers, carriers, agents] = await Promise.all([api.GET("/v1/numbers"), api.GET("/v1/carrier-accounts"), api.GET("/v1/agents")]);
  const writable = can(role, "numbers:write");
  const agentOptions = agents.data ? agents.data.map((a) => ({ id: a.id, name: a.name })) : null;
  const nameOf = (id: string | null) => (id ? (agentOptions?.find((a) => a.id === id)?.name ?? "Unknown agent") : "None");
  return (
    <>
      <h1 className="text-2xl font-semibold">Numbers</h1>
      {!numbers.data ? (
        <Alert tone="error">Could not load numbers. Reload the page to try again.</Alert>
      ) : numbers.data.length === 0 ? (
        <p className="text-sm text-muted">No numbers registered yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-line bg-surface">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Registered numbers</caption>
            <thead>
              <tr className="border-b border-line">
                <th scope="col" className="p-3 font-medium">Number</th>
                <th scope="col" className="p-3 font-medium">Alias</th>
                <th scope="col" className="p-3 font-medium">Inbound</th>
                <th scope="col" className="p-3 font-medium">Reserve slots</th>
                <th scope="col" className="p-3 font-medium">Default agent</th>
                {writable && <th scope="col" className="p-3 font-medium">Edit</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {numbers.data.map((n) => (
                <tr key={n.id} className="align-top">
                  <td className="p-3 font-mono">
                    {n.e164}
                    {n.paused_at && <span className="ml-2 font-sans"><Badge>Paused</Badge></span>}
                  </td>
                  <td className="p-3">{n.alias ?? "—"}</td>
                  <td className="p-3">{n.inbound_enabled ? "On" : "Off"}</td>
                  <td className="p-3">{n.inbound_reserve_slots}</td>
                  <td className="p-3">{nameOf(n.inbound_default_agent_id)}</td>
                  {writable && (
                    <td className="p-3">
                      <details>
                        <summary className="cursor-pointer text-accent underline">
                          Edit<span className="sr-only"> {n.e164}</span>
                        </summary>
                        <div className="pt-3">
                          <NumberForm carriers={carriers.data ?? []} agents={agentOptions} number={n} />
                        </div>
                      </details>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {writable &&
        (carriers.data ? (
          <section aria-labelledby="register-heading" className="flex flex-col gap-4">
            <h2 id="register-heading" className="text-lg font-semibold">Register a number</h2>
            <NumberForm carriers={carriers.data} agents={agentOptions} />
          </section>
        ) : (
          <Alert tone="error">Could not load carrier accounts. Reload the page to try again.</Alert>
        ))}
    </>
  );
}
