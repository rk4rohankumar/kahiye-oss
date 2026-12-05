"use client";

import { useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { VariableRows } from "@/components/preview/VariableRows";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { retryMessage } from "@/lib/auth";
import { can } from "@/lib/tenant";
import type { components } from "@/lib/api/schema";
import { rowsToVariables, type VariableRow } from "@/lib/variables";

type Response = components["schemas"]["PreviewResponse"];
export type PreviewNumber = { id: string; e164: string; alias: string | null };

const WRAPPERS = new Set(["body"]);

function problemsOf(body: ApiErrorBody): { path: string; msg: string }[] {
  return (body.errors ?? []).map(({ loc, msg }) => {
    let start = 0;
    while (start < loc.length && WRAPPERS.has(String(loc[start]))) start += 1;
    return { path: loc.slice(start).join("."), msg };
  });
}

const PRE = "max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md border border-edge bg-surface p-3 font-mono text-sm";

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export function PreviewPanel({ agentSlug, numbers }: { agentSlug: string; numbers: PreviewNumber[] | null }) {
  const { tenantId, role } = useTenant();
  const [direction, setDirection] = useState<"inbound" | "outbound">("inbound");
  const [draft, setDraft] = useState(true);
  const [rows, setRows] = useState<VariableRow[]>([]);
  const [callee, setCallee] = useState("");
  const [numberId, setNumberId] = useState(numbers?.[0]?.id ?? "");
  const [party, setParty] = useState("");
  const [partyError, setPartyError] = useState<string>();
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const [calleeError, setCalleeError] = useState<string>();
  const [message, setMessage] = useState<string | null>(null);
  const [problems, setProblems] = useState<{ path: string; msg: string }[]>([]);
  const [result, setResult] = useState<Response | null>(null);
  const [stale, setStale] = useState(false);
  const [pending, setPending] = useState(false);

  if (!can(role, "config:write")) return <Alert>You need editor access to preview a call.</Alert>;

  const edited = () => setStale(result !== null);

  async function run() {
    if (pending) return;
    const { variables, errors: errs } = rowsToVariables(rows);
    let parsed: unknown;
    let cErr: string | undefined;
    if (callee.trim()) {
      try {
        parsed = JSON.parse(callee);
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) cErr = "Callee fixture must be a JSON object.";
      } catch (e) {
        cErr = `Callee fixture is not valid JSON: ${(e as Error).message}`;
      }
    }
    const number = numbers?.find((n) => n.id === numberId);
    const other = party.trim();
    const pErr = direction === "outbound" && !other ? "Enter the callee's number." : undefined;
    setRowErrors(errs);
    setCalleeError(cErr);
    setPartyError(pErr);
    if (cErr || pErr || !number || Object.keys(errs).length) return;
    const numbersBody =
      direction === "inbound"
        ? { phone_number_id: number.id, to_e164: number.e164, ...(other ? { from_e164: other } : {}) }
        : { phone_number_id: number.id, from_e164: number.e164, to_e164: other };

    setPending(true);
    setMessage(null);
    setProblems([]);
    try {
      const { data, response, error } = await browserApi(tenantId).POST("/v1/preview/call", {
        body: { direction, ...numbersBody, agent: agentSlug, draft, live_lookup: false, variables, ...(parsed ? { callee: parsed as components["schemas"]["CalleeContext"] } : {}) },
      });
      if (data) {
        setResult(data);
        setStale(false);
      } else {
        setResult(null);
        if (response.status === 429) setMessage(retryMessage(response));
        else if (response.status === 422 && (error as ApiErrorBody | undefined)?.code === "validation_failed") {
          setProblems(problemsOf(error as ApiErrorBody));
          setMessage(messageOf(error));
        } else setMessage(messageOf(error));
      }
    } catch {
      setResult(null);
      setMessage(NETWORK_ERROR);
    } finally {
      setPending(false);
    }
  }

  const warnings = result ? [...result.warnings, ...result.routing_trace.warnings] : [];
  const flow = result?.compiled.flow;

  return (
    <div className="flex flex-col gap-6">
      <Alert>Preview compiles the plan only. No call is placed and nothing is saved.</Alert>
      {numbers === null && <Alert tone="error">Could not load numbers. Reload to try again.</Alert>}
      {numbers?.length === 0 && <Alert>Register a number before previewing a call.</Alert>}
      <form
        noValidate
        className="flex flex-col gap-4"
        onChange={edited}
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <div className="flex flex-wrap items-end gap-4">
          <Select id="preview-direction" label="Direction" value={direction} onChange={(e) => setDirection(e.target.value as "inbound" | "outbound")}>
            <option value="inbound">Inbound</option>
            <option value="outbound">Outbound</option>
          </Select>
          {numbers && numbers.length > 0 && (
            <Select id="preview-number" label="Number" value={numberId} onChange={(e) => setNumberId(e.target.value)}>
              {numbers.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.alias ? `${n.e164} (${n.alias})` : n.e164}
                </option>
              ))}
            </Select>
          )}
          <Field
            id="preview-party"
            label={direction === "inbound" ? "Caller number" : "Callee number"}
            hint={direction === "inbound" ? "Optional. International format, for example +9190000000xx." : "International format, for example +9190000000xx."}
            inputMode="tel"
            value={party}
            error={partyError}
            onChange={(e) => setParty(e.target.value)}
          />
          <label className="flex min-h-10 items-center gap-2 text-sm font-medium">
            <input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} />
            Use the unpublished draft
          </label>
        </div>
        <fieldset className="flex flex-col gap-3">
          <legend className="text-sm font-medium">Variables</legend>
          <VariableRows
            idPrefix="pv"
            rows={rows}
            errors={rowErrors}
            onChange={(next) => {
              if (next.length !== rows.length) edited();
              setRows(next);
            }}
          />
        </fieldset>
        <div className="flex flex-col gap-1">
          <label htmlFor="preview-callee" className="text-sm font-medium">
            Callee fixture (JSON)
          </label>
          <textarea
            id="preview-callee"
            rows={5}
            spellCheck={false}
            value={callee}
            aria-invalid={calleeError ? true : undefined}
            aria-describedby={calleeError ? "preview-callee-error" : undefined}
            onChange={(e) => setCallee(e.target.value)}
            className="rounded-md border border-edge bg-surface p-3 font-mono text-sm"
          />
          {calleeError && (
            <p id="preview-callee-error" className="text-sm text-danger">
              {calleeError}
            </p>
          )}
        </div>
        <div>
          <Button type="submit" disabled={pending || !numbers?.length}>
            {pending ? "Running…" : "Run preview"}
          </Button>
        </div>
      </form>

      <div aria-live="polite" className="flex flex-col gap-2">
        {message && <Alert tone="error">{message}</Alert>}
        {problems.length > 0 && (
          <ul className="list-disc pl-5 text-sm text-danger">
            {problems.map(({ path, msg }, i) => (
              <li key={i}>
                {path ? (
                  <>
                    <code className="font-mono">{path}</code>: {msg}
                  </>
                ) : (
                  msg
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      {result && flow && (
        <div className="flex flex-col gap-6">
          {stale && <Alert tone="warn">Inputs changed since this preview ran. Run it again to see the new plan.</Alert>}
          {warnings.length > 0 && (
            <Alert tone="warn">
              <p className="font-medium">Warnings</p>
              <ul className="list-disc pl-5">
                {warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </Alert>
          )}
          <Section title="Routing trace">
            <p className="text-sm">
              Chosen: language <code className="font-mono">{result.routing_trace.chosen.language}</code>, source <code className="font-mono">{result.routing_trace.chosen.source}</code>
            </p>
            <div className="overflow-x-auto">
              <table aria-label="Routing rules" className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-edge">
                    <th className="py-1 pr-4">Rule</th>
                    <th className="py-1 pr-4">Matched</th>
                    <th className="py-1">First failed check</th>
                  </tr>
                </thead>
                <tbody>
                  {result.routing_trace.rules.map((r) => (
                    <tr key={r.rule_id} className="border-b border-edge">
                      <td className="py-1 pr-4 font-mono">{r.rule_id}</td>
                      <td className="py-1 pr-4">{r.matched ? "Yes" : "No"}</td>
                      <td className="py-1 font-mono">{r.first_failed_leaf ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
          <Section title="Role message">
            <pre className={PRE}>{flow.role_message}</pre>
          </Section>
          <Section title="Nodes">
            {Object.entries(flow.nodes).map(([name, node]) => (
              <div key={name} className="flex flex-col gap-2">
                <h3 className="font-medium">
                  {name}
                  {name === flow.initial_node && <span className="text-sm text-muted"> (initial)</span>}
                </h3>
                {node.task_messages.map((m, i) => (
                  <pre key={i} className={PRE}>
                    {m.content}
                  </pre>
                ))}
                <p className="text-sm text-muted">Functions</p>
                {node.functions.length ? (
                  <ul className="list-disc pl-5 font-mono text-sm">
                    {node.functions.map((f) => (
                      <li key={f.name}>{f.name}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm">None</p>
                )}
              </div>
            ))}
          </Section>
          <Section title="Fixed texts">
            <ul className="flex flex-col gap-2 text-sm">
              {Object.entries(result.compiled.fixed_texts).map(([key, byLocale]) => (
                <li key={key}>
                  <code className="font-mono">{key}</code>
                  <ul className="pl-4">
                    {Object.entries(byLocale).map(([locale, t]) => (
                      <li key={locale} className="break-words">
                        <span className="font-mono">{locale}</span>: <span>{t.text}</span>
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          </Section>
          <p className="text-sm">
            Config hash <code className="break-all font-mono">{result.config_hash}</code>
          </p>
        </div>
      )}
    </div>
  );
}
