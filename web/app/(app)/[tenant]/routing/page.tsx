import { RuleEditor, type Choice } from "@/components/routing/RuleEditor";
import { Simulator } from "@/components/routing/Simulator";
import { UnsavedEdits } from "@/components/routing/UnsavedEdits";
import { Alert } from "@/components/ui/Alert";
import { resolveTenant } from "@/lib/api/resolve";
import { serverApi } from "@/lib/api/server";
import { can } from "@/lib/tenant";

export const metadata = { title: "Routing" };

type Config = { id: string; name: string; current_version_id: string | null };
const choices = (list: Config[]): Choice[] => list.map((c) => ({ id: c.id, name: c.name, published: c.current_version_id !== null }));
const versions = (list: Config[]) => list.map((c) => ({ name: c.name, versionId: c.current_version_id }));

export default async function RoutingPage({ params }: { params: Promise<{ tenant: string }> }) {
  const { tenant } = await params;
  const { tenantId, role } = await resolveTenant(tenant);
  const api = await serverApi(tenantId);
  const [rules, fields, agents, personas, numbers, history] = await Promise.all([
    api.GET("/v1/routing/rules"),
    api.GET("/v1/routing/fields"),
    api.GET("/v1/agents"),
    api.GET("/v1/personas"),
    api.GET("/v1/numbers"),
    api.GET("/v1/routing/rules/history"),
  ]);
  const writer = can(role, "config:write");
  const loaded = rules.data && fields.data && agents.data && personas.data;

  return (
    <>
      <h1 className="text-2xl font-semibold">Routing</h1>
      <section aria-labelledby="routing-help" className="flex max-w-3xl flex-col gap-2 text-sm text-muted">
        <h2 id="routing-help" className="sr-only">
          How routing rules work
        </h2>
        <p>
          Rules are checked from the top. The first enabled rule whose conditions match picks the agent, persona and call variables; calls that
          no rule matches go to &ldquo;Everyone else&rdquo;. Reorder rules by dragging the handle or with Move up and Move down.
        </p>
        <ul className="list-disc pl-5">
          <li>
            A condition on a field that is missing or has the wrong type is false. That includes &ldquo;is not&rdquo; and &ldquo;is none of&rdquo;;
            use &ldquo;is missing&rdquo; to match calls without a value.
          </li>
          <li>Time windows include the start and exclude the end, and can wrap past midnight: 22:00 to 06:00 covers the night.</li>
          <li>A rule can have up to 20 conditions and three levels of nesting. &ldquo;Not&rdquo; counts as a level.</li>
        </ul>
      </section>
      {!loaded ? (
        <Alert tone="error">Could not load the routing rules. Reload the page to try again.</Alert>
      ) : (
        <UnsavedEdits>
          {!writer && <Alert>You can view the rules. Editors and admins can change them.</Alert>}
          <section aria-labelledby="rules-heading" className="flex flex-col gap-4">
            <h2 id="rules-heading" className="text-lg font-semibold">
              Rules
            </h2>
            <RuleEditor initial={rules.data} fields={fields.data} agents={choices(agents.data)} personas={choices(personas.data)} history={history.data ?? null} />
          </section>
          {writer && (
            <section aria-labelledby="simulator-heading" className="flex flex-col gap-4">
              <h2 id="simulator-heading" className="text-lg font-semibold">
                Simulator
              </h2>
              <Simulator
                numbers={numbers.data ? numbers.data.map((n) => ({ id: n.id, e164: n.e164, alias: n.alias })) : null}
                agents={versions(agents.data)}
                personas={versions(personas.data)}
                ruleNames={Object.fromEntries(rules.data.rules.flatMap((r) => (r.id ? [[r.id, r.name]] : [])))}
              />
            </section>
          )}
        </UnsavedEdits>
      )}
    </>
  );
}
