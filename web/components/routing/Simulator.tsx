"use client";

import { useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { useUnsaved } from "@/components/routing/UnsavedEdits";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { retryMessage } from "@/lib/auth";
import { simulatorBody, stripBody, type PreviewResponse } from "@/lib/routing";

export type SimNumber = { id: string; e164: string; alias: string | null };
export type Versioned = { name: string; versionId: string | null };
type Decision = PreviewResponse["routing_trace"];

const SOURCES: Record<Decision["chosen"]["source"], string> = {
  request: "The request",
  campaign_fixed: "The campaign",
  lookup_override: "The lookup API",
  rule: "A rule",
  number_default: "The number's default agent",
  campaign_routed: "The campaign",
  tenant_default: "Everyone else (the default agent)",
};
const OUTCOMES: Record<NonNullable<Decision["lookup"]>["outcome"], string> = {
  matched: "Matched",
  ambiguous: "Several matches",
  unmatched: "No match",
  timeout: "Timed out",
  error: "Error",
  circuit_open: "Paused after repeated failures",
  not_configured: "Not configured",
};

function nameOf(list: Versioned[], versionId: string | null | undefined, none: string): string {
  if (!versionId) return none;
  return list.find((x) => x.versionId === versionId)?.name ?? `Version ${versionId}`;
}

function Row({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap gap-x-2">
      <dt className="font-medium">{term}:</dt>
      <dd>{children}</dd>
    </div>
  );
}

type Props = { numbers: SimNumber[] | null; agents: Versioned[]; personas: Versioned[]; ruleNames: Record<string, string> };

export function Simulator({ numbers, agents, personas, ruleNames }: Props) {
  const { tenantId } = useTenant();
  const { dirty } = useUnsaved();
  const [direction, setDirection] = useState<"inbound" | "outbound">("inbound");
  const [numberId, setNumberId] = useState(numbers?.[0]?.id ?? "");
  const [phone, setPhone] = useState("");
  const [at, setAt] = useState("");
  const [liveLookup, setLiveLookup] = useState(false);
  const [phoneError, setPhoneError] = useState<string>();
  const [message, setMessage] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [result, setResult] = useState<PreviewResponse | null>(null);
  const [pending, setPending] = useState(false);

  async function run() {
    if (pending) return;
    const pErr = direction === "outbound" && !phone.trim() ? "Enter the callee's phone." : undefined;
    setPhoneError(pErr);
    if (pErr || !numberId) return;
    setPending(true);
    setMessage(null);
    setProblems([]);
    try {
      const { data, error, response } = await browserApi(tenantId).POST("/v1/preview/call", {
        body: simulatorBody({ direction, numberId, phone, at, liveLookup }),
      });
      setResult(data ?? null);
      if (!data) {
        const body = error as ApiErrorBody | undefined;
        setMessage(response.status === 429 ? retryMessage(response) : messageOf(error));
        setProblems((body?.errors ?? []).map((e) => `${stripBody(e.loc).join(".")}: ${e.msg}`));
      }
    } catch {
      setResult(null);
      setMessage(NETWORK_ERROR);
    } finally {
      setPending(false);
    }
  }

  const decision = result?.routing_trace;
  const warnings = result ? [...new Set([...result.warnings, ...result.routing_trace.warnings])] : [];

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        Shows which agent a call would get under the saved rules. Nothing is called or stored. Save your edits first to simulate them.
      </p>
      {dirty && <Alert tone="warn">You have unsaved edits; the simulator uses the saved rules.</Alert>}
      {numbers === null && <Alert tone="error">Could not load numbers. Reload the page to try again.</Alert>}
      {numbers?.length === 0 && <Alert>Register a number before simulating a call.</Alert>}
      <form
        noValidate
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <Select id="sim-direction" label="Direction" value={direction} onChange={(e) => setDirection(e.target.value as "inbound" | "outbound")}>
            <option value="inbound">Inbound</option>
            <option value="outbound">Outbound</option>
          </Select>
          {numbers && numbers.length > 0 && (
            <Select id="sim-number" label="Our number" value={numberId} onChange={(e) => setNumberId(e.target.value)}>
              {numbers.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.alias ? `${n.e164} (${n.alias})` : n.e164}
                </option>
              ))}
            </Select>
          )}
          <Field
            id="sim-phone"
            label={direction === "inbound" ? "Caller phone" : "Callee phone"}
            hint={direction === "inbound" ? "Optional. International format, for example +9190000000xx." : "International format, for example +9190000000xx."}
            inputMode="tel"
            value={phone}
            error={phoneError}
            onChange={(e) => setPhone(e.target.value)}
          />
          <Field id="sim-at" label="Date and time" type="datetime-local" hint="Optional. Your local time; empty means now." value={at} onChange={(e) => setAt(e.target.value)} />
        </div>
        <label className="flex min-h-10 items-center gap-2 text-sm font-medium">
          <input type="checkbox" checked={liveLookup} onChange={(e) => setLiveLookup(e.target.checked)} />
          Ask the lookup API
        </label>
        <div>
          <Button type="submit" disabled={pending || !numbers?.length}>
            {pending ? "Running…" : "Run"}
          </Button>
        </div>
      </form>

      <div aria-live="polite" className="flex flex-col gap-4">
        {message && (
          <Alert tone="error">
            <p>{message}</p>
            {problems.length > 0 && (
              <ul className="list-disc pl-5">
                {problems.map((p, i) => (
                  <li key={i}>{p}</li>
                ))}
              </ul>
            )}
          </Alert>
        )}
        {decision && (
          <>
            <dl className="flex flex-col gap-1 text-sm">
              <Row term="Agent">{nameOf(agents, decision.chosen.agent_version_id, "None")}</Row>
              <Row term="Persona">{nameOf(personas, decision.chosen.persona_version_id, "The agent's default")}</Row>
              <Row term="Language">{decision.chosen.language}</Row>
              <Row term="Chosen by">{`${SOURCES[decision.chosen.source]} (rank ${decision.chosen.rank})`}</Row>
              <Row term="Lookup">
                {decision.lookup ? OUTCOMES[decision.lookup.outcome] : "Not asked"}
                {decision.lookup?.latency_ms != null && ` in ${decision.lookup.latency_ms} ms`}
              </Row>
              {decision.override && (
                <Row term="Lookup override">{decision.override.applied ? "Applied" : `Rejected${decision.override.rejected_reason ? `: ${decision.override.rejected_reason}` : ""}`}</Row>
              )}
            </dl>
            {decision.rules.length === 0 ? (
              <p className="text-sm text-muted">No enabled rules were checked.</p>
            ) : (
              <div className="overflow-x-auto rounded-md border border-line bg-surface">
                <table className="w-full text-left text-sm">
                  <caption className="sr-only">Rule trace</caption>
                  <thead>
                    <tr className="border-b border-line">
                      <th scope="col" className="p-2 font-medium">Rule</th>
                      <th scope="col" className="p-2 font-medium">Matched</th>
                      <th scope="col" className="p-2 font-medium">First failed condition</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {decision.rules.map((r) => (
                      <tr key={r.rule_id}>
                        <td className="p-2">{ruleNames[r.rule_id] ?? r.rule_id}</td>
                        <td className="p-2">{r.matched ? "Yes" : "No"}</td>
                        <td className="p-2 font-mono">{r.first_failed_leaf ?? ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {warnings.length > 0 && (
              <Alert tone="warn">
                <p className="font-medium">Warnings</p>
                <ul className="list-disc pl-5">
                  {warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </Alert>
            )}
          </>
        )}
      </div>
    </div>
  );
}
