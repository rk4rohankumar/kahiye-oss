"use client";

import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { ConflictNotice, type Conflict } from "@/components/agents/ConflictNotice";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";
import { diffConfigs } from "@/lib/diff";
import { flowErrors, flowToGraph, STEP_TOOLS, stepIdProblem, toolWarnings, TAKE_MESSAGE, type AgentFlow, type FlowExit, type FlowStep } from "@/lib/flow";
import { can } from "@/lib/tenant";

const FlowGraph = dynamic(() => import("@/components/flow/FlowGraph"), {
  ssr: false,
  loading: () => <p className="text-sm text-muted">Loading graph…</p>,
});

type Resource = components["schemas"]["ConfigResource"];
type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const AVAILABLE_TOOLS = ["transfer_to_human", "switch_language"];
const without = <T,>(r: Record<number, T>, i: number) => Object.fromEntries(Object.entries(r).filter(([k]) => Number(k) !== i)) as Record<number, T>;
const obj = (v: unknown): Json => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Json) : {});
const TOOL_LABEL = (t: string) => t.replaceAll("_", " ");

function startFlow(config: Json): AgentFlow {
  const flow = obj(config.flow);
  return { initial: typeof flow.initial === "string" ? flow.initial : "", nodes: obj(flow.nodes) as AgentFlow["nodes"] };
}

function toggle(list: string[] | undefined, value: string, on: boolean) {
  const rest = (list ?? []).filter((x) => x !== value);
  return on ? [...rest, value] : rest;
}

export function StepEditor({ resource }: { resource: Resource }) {
  const router = useRouter();
  const { tenantId, role, status } = useTenant();
  const writable = can(role, "config:write") && status === "active";
  const config = obj(resource.draft_config);
  const [flow, setFlow] = useState<AgentFlow>(() => startFlow(config));
  const [revision, setRevision] = useState(resource.revision);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [saved, setSaved] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [serverFields, setServerFields] = useState<Record<string, string>>({});
  const [idDrafts, setIdDrafts] = useState<Record<number, string>>({});
  const [idErrors, setIdErrors] = useState<Record<number, string>>({});
  const focusStep = useRef<number | null>(null);
  const headings = useRef<(HTMLHeadingElement | null)[]>([]);
  const addButton = useRef<HTMLButtonElement>(null);
  const alert = useRef<HTMLDivElement>(null);
  const fieldKeys = (Array.isArray(config.fields) ? config.fields : []).map((f: Json) => String(f.key));
  const ids = Object.keys(flow.nodes);
  const problems = flowErrors(flow);
  const warnings = toolWarnings(flow, obj(obj(config.tools).builtins));
  useEffect(() => {
    if (focusStep.current === null) return;
    (headings.current[focusStep.current] ?? addButton.current)?.focus();
    focusStep.current = null;
  });
  const graph = flowToGraph(flow);
  const stepPrefix = (id: string) => `flow.nodes.${id}.`;
  const unmatched = Object.entries(serverFields).filter(([path]) => !ids.some((id) => path.startsWith(stepPrefix(id))));

  const edit = (next: AgentFlow) => {
    setFlow(next);
    setSaved(false);
  };
  const setNodes = (entries: [string, FlowStep][]) => edit({ ...flow, nodes: Object.fromEntries(entries) });
  const patchStep = (id: string, changes: Partial<FlowStep>) => edit({ ...flow, nodes: { ...flow.nodes, [id]: { ...flow.nodes[id]!, ...changes } } });
  const patchExit = (id: string, i: number, changes: Partial<FlowExit>) => patchStep(id, { exits: (flow.nodes[id]!.exits ?? []).map((x, j) => (j === i ? { ...x, ...changes } : x)) });

  function commitId(i: number, id: string) {
    const next = idDrafts[i];
    if (next === undefined || next === id) {
      setIdDrafts((d) => without(d, i));
      setIdErrors((d) => without(d, i));
      return;
    }
    const problem = stepIdProblem(flow, id, next);
    if (problem) {
      setIdErrors((e) => ({ ...e, [i]: problem }));
      return;
    }
    const entries = Object.entries(flow.nodes).map(([key, step]): [string, FlowStep] => {
      const exits = step.exits?.map((x) => (x.to === id ? { ...x, to: next } : x));
      return [key === id ? next : key, exits ? { ...step, exits } : step];
    });
    edit({ initial: flow.initial === id ? next : flow.initial, nodes: Object.fromEntries(entries) });
    setIdDrafts((d) => without(d, i));
    setIdErrors((d) => without(d, i));
  }

  function addStep() {
    let n = ids.length + 1;
    while (Object.hasOwn(flow.nodes, `step_${n}`)) n++;
    edit({ ...flow, nodes: { ...flow.nodes, [`step_${n}`]: { instructions: "" } } });
  }

  function move(i: number, by: number) {
    const entries = Object.entries(flow.nodes);
    const [item] = entries.splice(i, 1);
    entries.splice(i + by, 0, item!);
    setNodes(entries);
    setIdDrafts({});
    setIdErrors({});
    focusStep.current = i + by;
  }

  function removeStep(i: number, id: string) {
    setNodes(Object.entries(flow.nodes).filter(([key]) => key !== id));
    setIdDrafts({});
    setIdErrors({});
    focusStep.current = Math.min(i, ids.length - 2);
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (pending || !writable || problems.length > 0) {
      alert.current?.focus();
      return;
    }
    setPending(true);
    setSaved(false);
    setMessage(null);
    setServerFields({});
    setConflict(null);
    const next = { ...config, flow };
    const api = browserApi(tenantId);
    try {
      const { response, data, error } = await api.PUT("/v1/agents/{config_id}/draft", {
        params: { path: { config_id: resource.id }, header: { "If-Match": String(revision) } },
        body: { config: next },
      });
      if (response.ok && data) {
        setRevision(data.revision);
        setSaved(true);
        router.refresh();
      } else if (response.status === 412) await loadConflict(next);
      else {
        const failure = failureOf(response, error);
        setServerFields(failure.fields);
        setMessage(failure.form ?? "Some steps need attention.");
      }
    } catch {
      setMessage(NETWORK_ERROR);
    } finally {
      setPending(false);
      alert.current?.focus();
    }
  }

  async function loadConflict(mine: Json) {
    setConflict({ phase: "mismatch" });
    try {
      const { data } = await browserApi(tenantId).GET("/v1/agents/{config_id}", { params: { path: { config_id: resource.id } } });
      if (data) setConflict({ phase: "mismatch", theirs: data.revision, diff: diffConfigs(data.draft_config, mine) });
      else setMessage("Could not load the other version to compare.");
    } catch {
      setMessage(NETWORK_ERROR);
    }
  }

  function adoptTheirRevision() {
    if (conflict?.theirs === undefined) return;
    setRevision(conflict.theirs);
    setConflict({ phase: "refreshed" });
  }

  const targets = [...ids, TAKE_MESSAGE];

  return (
    <form onSubmit={save} className="flex max-w-3xl flex-col gap-6" noValidate>
      <div ref={alert} tabIndex={-1} className="outline-none" aria-live="assertive">
        {message && <Alert tone="error">{message}</Alert>}
        <ConflictNotice conflict={conflict} onAdopt={adoptTheirRevision} />
        {unmatched.length > 0 && (
          <Alert tone="error">
            <ul className="list-disc pl-5">
              {unmatched.map(([path, msg]) => (
                <li key={path}>
                  {path}: {msg}
                </li>
              ))}
            </ul>
          </Alert>
        )}
        {problems.length > 0 && (
          <Alert tone="error">
            <p>Fix these before saving:</p>
            <ul className="list-disc pl-5">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </Alert>
        )}
      </div>
      {saved && <Alert tone="ok">Draft saved.</Alert>}
      {!writable && <Alert>{status === "active" ? "You can view this agent but not change it." : "This workspace is read-only."}</Alert>}

      <section aria-labelledby="graph-title" className="flex flex-col gap-2">
        <h2 id="graph-title" className="text-lg font-semibold">
          Flow graph
        </h2>
        <FlowGraph flow={flow} />
        <ul className="sr-only" aria-label="Flow steps and exits">
          {graph.nodes.map((n) => (
            <li key={n.id}>
              {n.id}
              {n.initial ? " (initial step)" : ""}
              {n.platform ? " (platform step)" : ""}
            </li>
          ))}
          {graph.edges.map((e) => (
            <li key={e.id}>{`${e.source} to ${e.target} on ${e.label}`}</li>
          ))}
        </ul>
      </section>

      <fieldset disabled={!writable} className="flex flex-col gap-4 rounded-md border border-line p-4">
        <legend className="px-1 text-lg font-semibold">Steps</legend>
        <Select id="initial-step" label="Initial step" value={flow.initial} onChange={(e) => edit({ ...flow, initial: e.target.value })}>
          {!Object.hasOwn(flow.nodes, flow.initial) && <option value={flow.initial}>{flow.initial ? `${flow.initial} (missing)` : "Choose a step"}</option>}
          {ids.map((id) => (
            <option key={id} value={id}>
              {id}
            </option>
          ))}
        </Select>

        {ids.map((id, i) => {
          const step = flow.nodes[id]!;
          return (
            <fieldset key={i} aria-labelledby={`step-${i}-heading`} className="flex flex-col gap-3 rounded-md border border-line p-4">
              <h3 id={`step-${i}-heading`} ref={(el) => { headings.current[i] = el; }} tabIndex={-1} className="text-sm font-medium outline-none">
                Step {i + 1}
              </h3>
              <Field id={`step-${i}-id`} label={`Step ${i + 1} id`} error={idErrors[i]} value={idDrafts[i] ?? id} onChange={(e) => setIdDrafts((d) => ({ ...d, [i]: e.target.value }))} onBlur={() => commitId(i, id)} />
              {(warnings[id] ?? []).map((w) => (
                <Alert key={w}>{w}</Alert>
              ))}
              {Object.entries(serverFields)
                .filter(([path]) => path.startsWith(stepPrefix(id)))
                .map(([path, msg]) => (
                  <p key={path} className="text-sm text-danger">
                    {path.slice(stepPrefix(id).length)}: {msg}
                  </p>
                ))}
              <div className="flex flex-col gap-1">
                <label htmlFor={`step-${i}-instructions`} className="text-sm font-medium">
                  {`Step ${id} instructions`}
                </label>
                <textarea id={`step-${i}-instructions`} rows={4} value={step.instructions} onChange={(e) => patchStep(id, { instructions: e.target.value })} className="rounded-md border border-edge bg-surface px-3 py-2 text-sm" />
              </div>
              <Select id={`step-${i}-context`} label={`Step ${id} context strategy`} value={step.context_strategy ?? "append"} onChange={(e) => patchStep(id, { context_strategy: e.target.value as "append" | "summarize" })}>
                <option value="append">Append</option>
                <option value="summarize">Summarize</option>
              </Select>
              <fieldset className="flex flex-wrap gap-x-4">
                <legend className="text-sm font-medium">{`Step ${id} tools`}</legend>
                {STEP_TOOLS.map((t) => (
                  <label key={t} className="flex min-h-10 items-center gap-2 text-sm">
                    <input type="checkbox" checked={AVAILABLE_TOOLS.includes(t) && (step.tools ?? []).includes(t)} disabled={!AVAILABLE_TOOLS.includes(t)} onChange={(e) => patchStep(id, { tools: toggle(step.tools, t, e.target.checked) })} />
                    {TOOL_LABEL(t)}
                    {!AVAILABLE_TOOLS.includes(t) && <span className="text-muted">(later release)</span>}
                  </label>
                ))}
              </fieldset>
              <fieldset className="flex flex-wrap gap-x-4">
                <legend className="text-sm font-medium">{`Step ${id} fields`}</legend>
                {fieldKeys.length === 0 && <p className="text-sm text-muted">Define fields on the agent page first.</p>}
                {fieldKeys.map((k: string) => (
                  <label key={k} className="flex min-h-10 items-center gap-2 text-sm">
                    <input type="checkbox" checked={(step.fields ?? []).includes(k)} onChange={(e) => patchStep(id, { fields: toggle(step.fields, k, e.target.checked) })} />
                    {k}
                  </label>
                ))}
              </fieldset>

              {(step.exits ?? []).map((x, j) => (
                <fieldset key={j} className="flex flex-col gap-3 rounded-md border border-line p-3">
                  <legend className="px-1 text-sm font-medium">{`Step ${id} exit ${j + 1}`}</legend>
                  <Field id={`step-${i}-exit-${j}-name`} label={`Step ${id} exit ${j + 1} name`} value={x.name} onChange={(e) => patchExit(id, j, { name: e.target.value })} />
                  <Field id={`step-${i}-exit-${j}-description`} label={`Step ${id} exit ${j + 1} description`} value={x.description} onChange={(e) => patchExit(id, j, { description: e.target.value })} />
                  <Select id={`step-${i}-exit-${j}-to`} label={`Step ${id} exit ${j + 1} goes to`} value={x.to} onChange={(e) => patchExit(id, j, { to: e.target.value })}>
                    {!targets.includes(x.to) && <option value={x.to}>{x.to ? `${x.to} (missing)` : "Choose a step"}</option>}
                    {targets.map((t) => (
                      <option key={t} value={t}>
                        {t === TAKE_MESSAGE ? "take_message (take a message)" : t}
                      </option>
                    ))}
                  </Select>
                  <fieldset className="flex flex-wrap gap-x-4">
                    <legend className="text-sm font-medium">{`Step ${id} exit ${j + 1} requires fields`}</legend>
                    {fieldKeys.map((k: string) => (
                      <label key={k} className="flex min-h-10 items-center gap-2 text-sm">
                        <input type="checkbox" checked={(x.requires_fields ?? []).includes(k)} onChange={(e) => patchExit(id, j, { requires_fields: toggle(x.requires_fields, k, e.target.checked) })} />
                        {k}
                      </label>
                    ))}
                  </fieldset>
                  <div>
                    <Button variant="secondary" onClick={() => patchStep(id, { exits: (step.exits ?? []).filter((_, k) => k !== j) })}>
                      {`Remove exit ${j + 1} of step ${id}`}
                    </Button>
                  </div>
                </fieldset>
              ))}
              <div className="flex flex-wrap gap-2">
                <Button variant="secondary" onClick={() => patchStep(id, { exits: [...(step.exits ?? []), { name: "", description: "", to: TAKE_MESSAGE }] })}>
                  {`Add exit to step ${id}`}
                </Button>
                <Button variant="secondary" disabled={i === 0} onClick={() => move(i, -1)}>
                  {`Move step ${id} up`}
                </Button>
                <Button variant="secondary" disabled={i === ids.length - 1} onClick={() => move(i, 1)}>
                  {`Move step ${id} down`}
                </Button>
                <Button variant="danger" onClick={() => removeStep(i, id)}>
                  {`Remove step ${id}`}
                </Button>
              </div>
            </fieldset>
          );
        })}
        <div>
          <Button ref={addButton} variant="secondary" onClick={addStep}>
            Add step
          </Button>
        </div>
      </fieldset>

      {writable && (
        <div>
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : "Save draft"}
          </Button>
        </div>
      )}
    </form>
  );
}
