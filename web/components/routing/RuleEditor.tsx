"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { DefaultRow } from "@/components/routing/DefaultRow";
import { History } from "@/components/routing/History";
import { RuleCard, type Choice, type EditRule } from "@/components/routing/RuleCard";
import { useUnsaved } from "@/components/routing/UnsavedEdits";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { retryMessage } from "@/lib/auth";
import {
  conditionLocs,
  fromApi,
  issueFor,
  move,
  newLeaf,
  stripBody,
  toApi,
  type ApiIssue,
  type RoutingField,
  type RuleIssue,
  type RuleSetRevision,
  type RuleSetView,
} from "@/lib/routing";
import { can } from "@/lib/tenant";
import { rowsToVariables, type VariableRow } from "@/lib/variables";

export type { Choice } from "@/components/routing/RuleCard";

const MAX_RULES = 100;
type Rules = RuleSetView["rules"];
type Notice = { tone: "error" | "info" | "ok"; text: string; conflict?: boolean } | null;

function toRows(vars: Record<string, string | number | boolean>, key: string): VariableRow[] {
  return Object.entries(vars).map(([name, v], i) => ({
    id: `${key}-${i}`,
    name,
    kind: typeof v === "number" ? "number" : typeof v === "boolean" ? "boolean" : "string",
    value: String(v),
  }));
}

/** Keys are `${prefix}${index}`: the first render uses a fixed prefix so server and client markup (ids) agree. */
function toEdit(rules: Rules, prefix: string, warnings: RuleIssue[] = []): EditRule[] {
  return rules.map((r, i) => {
    const key = `${prefix}${i}`;
    return {
      key,
      id: r.id ?? null,
      name: r.name,
      enabled: r.enabled,
      cond: fromApi(r.conditions),
      agentId: r.agent_id,
      personaId: r.persona_id ?? "",
      vars: toRows(r.variables, key),
      issues: warnings.filter((w) => w.loc[0] === "rules" && w.loc[1] === i),
    };
  });
}

const defaultIssues = (warnings: RuleIssue[]) => warnings.filter((w) => w.loc[0] === "default_agent_id");

/** The PUT body for these editor rules, plus any call-variable errors keyed by rule key. */
function putBody(rules: EditRule[], defaultAgent: string) {
  const varErrors: Record<string, Record<string, string>> = {};
  const body = {
    default_agent_id: defaultAgent,
    rules: rules.map((r) => {
      const { variables, errors } = rowsToVariables(r.vars);
      if (Object.keys(errors).length) varErrors[r.key] = errors;
      return {
        ...(r.id ? { id: r.id } : {}),
        name: r.name.trim(),
        enabled: r.enabled,
        conditions: toApi(r.cond),
        agent_id: r.agentId,
        persona_id: r.personaId || null,
        variables,
      };
    }),
  };
  return { body, varErrors };
}

type Saved = { rules: Rules; defaultAgent: string };
const savedBody = (saved: Saved) => JSON.stringify(putBody(toEdit(saved.rules, "saved-"), saved.defaultAgent).body);

/** Every loc the editor shows next to a control; any other API issue goes in the summary so none is lost. */
function claimed(rules: EditRule[]): (string | number)[][] {
  const locs: (string | number)[][] = [["default_agent_id"]];
  rules.forEach((r, i) => {
    const base = ["rules", i];
    locs.push(base, ...["name", "agent_id", "persona_id", "variables"].map((f) => [...base, f]));
    for (const loc of conditionLocs(r.cond).values()) {
      for (const part of [[], ["field"], ["op"], ["value"]]) locs.push([...base, "conditions", ...loc, ...part]);
    }
  });
  return locs;
}

type Props = { initial: RuleSetView; fields: RoutingField[]; agents: Choice[]; personas: Choice[]; history: RuleSetRevision[] | null };

export function RuleEditor({ initial, fields, agents, personas, history }: Props) {
  const { tenantId, role, status } = useTenant();
  const router = useRouter();
  const writable = can(role, "config:write") && status !== "frozen";
  const seq = useRef(0);
  const prefix = () => `g${++seq.current}-`;
  const [rules, setRules] = useState(() => toEdit(initial.rules, "s", initial.warnings));
  const [defaultAgent, setDefaultAgent] = useState(initial.default_agent_id);
  const [defIssues, setDefIssues] = useState(() => defaultIssues(initial.warnings));
  const [version, setVersion] = useState(initial.ruleset_version);
  const [errors, setErrors] = useState<ApiIssue[]>([]);
  const [varErrors, setVarErrors] = useState<Record<string, Record<string, string>>>({});
  const [notice, setNotice] = useState<Notice>(null);
  const [announce, setAnnounce] = useState("");
  const [pending, setPending] = useState(false);
  const dragFrom = useRef<number | null>(null);
  const [dragging, setDragging] = useState(false);
  const [saved, setSaved] = useState<Saved>({ rules: initial.rules, defaultAgent: initial.default_agent_id });
  const baseline = useMemo(() => savedBody(saved), [saved]);
  const dirty = writable && JSON.stringify(putBody(rules, defaultAgent).body) !== baseline;
  const { setDirty } = useUnsaved();

  useEffect(() => {
    setDirty(dirty);
    if (!dirty) return;
    const guard = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty, setDirty]);
  const endDrag = () => {
    dragFrom.current = null;
    setDragging(false);
  };
  const buttons = useRef(new Map<string, HTMLButtonElement | null>());
  const [focusAfterMove, setFocusAfterMove] = useState<{ key: string; dir: "up" | "down" } | null>(null);

  useEffect(() => {
    if (!focusAfterMove) return;
    const { key, dir } = focusAfterMove;
    const preferred = buttons.current.get(`${key}-${dir}`);
    const other = buttons.current.get(`${key}-${dir === "up" ? "down" : "up"}`);
    (preferred && !preferred.disabled ? preferred : other)?.focus();
  }, [focusAfterMove]);

  const structural = (next: EditRule[]) => {
    setRules(next);
    setErrors([]);
    setNotice((n) => (n?.conflict ? n : null));
  };
  const patch = (key: string, p: Partial<EditRule>) => setRules((all) => all.map((r) => (r.key === key ? { ...r, ...p } : r)));
  const reorder = (from: number, to: number) => {
    const next = move(rules, from, to);
    if (next === rules) return;
    structural(next);
    const moved = rules[from]!;
    setAnnounce(`Moved ${moved.name.trim() || "the rule"} to position ${to + 1} of ${rules.length}.`);
    setFocusAfterMove({ key: moved.key, dir: to < from ? "up" : "down" });
  };
  const add = () => {
    const key = `n${++seq.current}`;
    const published = agents.filter((a) => a.published);
    const agentId = published.some((a) => a.id === defaultAgent) ? defaultAgent : (published[0]?.id ?? "");
    const leaf = newLeaf(fields.find((f) => f.field === "call.direction") ?? fields[0]);
    structural([...rules, { key, id: null, name: "", enabled: true, cond: { kind: "all", negate: false, items: [leaf] }, agentId, personaId: "", vars: [], issues: [] }]);
  };

  const adopt = (view: RuleSetView) => {
    setSaved({ rules: view.rules, defaultAgent: view.default_agent_id });
    setRules(toEdit(view.rules, prefix(), view.warnings));
    setDefaultAgent(view.default_agent_id);
    setDefIssues(defaultIssues(view.warnings));
    setVersion(view.ruleset_version);
    setErrors([]);
    setVarErrors({});
  };

  async function refetch(keepEdits: boolean) {
    setPending(true);
    try {
      const { data, error } = await browserApi(tenantId).GET("/v1/routing/rules");
      if (!data) return setNotice({ tone: "error", text: messageOf(error), conflict: true });
      if (keepEdits) {
        setSaved({ rules: data.rules, defaultAgent: data.default_agent_id });
        setVersion(data.ruleset_version);
        setNotice({ tone: "info", text: "Version updated. Press Save rules to replace the other changes with yours." });
      } else {
        adopt(data);
        setNotice({ tone: "info", text: "Loaded the latest rules." });
      }
    } catch {
      setNotice({ tone: "error", text: NETWORK_ERROR, conflict: true });
    } finally {
      setPending(false);
    }
  }

  async function save() {
    if (pending) return;
    const { body, varErrors: vErr } = putBody(rules, defaultAgent);
    setVarErrors(vErr);
    if (Object.keys(vErr).length) return setNotice({ tone: "error", text: "Fix the marked call variables, then save again." });
    setPending(true);
    setNotice(null);
    setErrors([]);
    try {
      const { data, error, response } = await browserApi(tenantId).PUT("/v1/routing/rules", { body, params: { header: { "If-Match": String(version) } } });
      if (data) {
        adopt(data);
        setNotice({ tone: "ok", text: "Rules saved." });
        router.refresh();
      } else if (response.status === 412) {
        setNotice({ tone: "error", text: "Rules changed elsewhere. Reload to see them.", conflict: true });
      } else if (response.status === 429) {
        setNotice({ tone: "error", text: retryMessage(response) });
      } else {
        const issues = (error as ApiErrorBody | undefined)?.errors ?? [];
        setErrors(issues);
        setNotice({ tone: "error", text: issues.length ? "The rules were not saved. Fix the marked fields." : messageOf(error) });
      }
    } catch {
      setNotice({ tone: "error", text: NETWORK_ERROR });
    } finally {
      setPending(false);
    }
  }

  const loadRevision = (rev: RuleSetRevision) => {
    setRules(toEdit(rev.rules, prefix()));
    setDefaultAgent(rev.default_agent_id);
    setDefIssues([]);
    setErrors([]);
    setVarErrors({});
    setNotice({ tone: "info", text: `Version ${rev.ruleset_version} is in the editor. Press Save rules to restore it.` });
  };

  const known = claimed(rules);
  const unclaimed = errors.filter((e) => !known.some((loc) => issueFor(loc, [e]) !== undefined));
  const stored = rules.filter((r) => r.issues.some((w) => w.severity === "error")).length;
  const defaultBroken = defIssues.some((w) => w.severity === "error");

  return (
    <div className="flex flex-col gap-4">
      {(stored > 0 || defaultBroken) && (
        <Alert tone="error">
          {stored > 0 && `Saved rules have errors (${stored} ${stored === 1 ? "rule" : "rules"} as last saved). `}
          {defaultBroken && "The default agent has an error. "}
          Saving is refused until every error is fixed.
        </Alert>
      )}
      <ol className="flex flex-col gap-4">
        {rules.map((r, i) => (
          <li key={r.key}>
            <RuleCard
              rule={r}
              index={i}
              count={rules.length}
              fields={fields}
              agents={agents}
              personas={personas}
              writable={writable}
              errors={errors}
              varErrors={varErrors[r.key] ?? {}}
              onChange={(p) => patch(r.key, p)}
              onMove={(to) => reorder(i, to)}
              onDelete={() => structural(rules.filter((x) => x.key !== r.key))}
              dropTarget={dragging}
              onDragStart={() => {
                dragFrom.current = i;
                setDragging(true);
              }}
              onDragEnd={endDrag}
              onDrop={() => {
                if (dragFrom.current !== null) reorder(dragFrom.current, i);
                endDrag();
              }}
              upRef={(el) => {
                buttons.current.set(`${r.key}-up`, el);
              }}
              downRef={(el) => {
                buttons.current.set(`${r.key}-down`, el);
              }}
            />
          </li>
        ))}
      </ol>
      {rules.length === 0 && <p className="text-sm text-muted">No rules yet, so every call goes to the default agent.</p>}
      <DefaultRow agentId={defaultAgent} agents={agents} writable={writable} error={issueFor(["default_agent_id"], errors)} issues={defIssues} onChange={setDefaultAgent} />
      <p role="status" className="sr-only">
        {announce}
      </p>
      <div aria-live="polite" className="flex flex-col gap-2">
        {notice && (
          <Alert tone={notice.tone === "ok" ? "ok" : notice.tone === "error" ? "error" : "info"}>
            <p>{notice.text}</p>
            {unclaimed.length > 0 && (
              <ul className="mt-1 list-disc pl-5">
                {unclaimed.map((e, i) => (
                  <li key={i}>
                    <code className="font-mono">{stripBody(e.loc).join(".")}</code>: {e.msg}
                  </li>
                ))}
              </ul>
            )}
            {notice.conflict && writable && (
              <div className="mt-2 flex flex-wrap gap-2">
                <Button variant="secondary" disabled={pending} onClick={() => void refetch(false)}>
                  Reload and discard my edits
                </Button>
                <Button variant="secondary" disabled={pending} onClick={() => void refetch(true)}>
                  Keep my edits
                </Button>
              </div>
            )}
          </Alert>
        )}
      </div>
      {writable && (
        <div className="flex flex-wrap gap-3">
          <Button variant="secondary" onClick={add} disabled={rules.length >= MAX_RULES || fields.length === 0}>
            Add rule
          </Button>
          <Button onClick={() => void save()} disabled={pending}>
            {pending ? "Saving…" : "Save rules"}
          </Button>
        </div>
      )}
      <History history={history} writable={writable} onLoad={loadRevision} />
    </div>
  );
}
