"use client";

import type { DragEvent, Ref } from "react";
import { ConditionBuilder } from "@/components/routing/ConditionBuilder";
import { VariableRows } from "@/components/preview/VariableRows";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { conditionLocs, issueFor, type ApiIssue, type Group, type RoutingField, type RuleIssue } from "@/lib/routing";
import type { VariableRow } from "@/lib/variables";

export type Choice = { id: string; name: string; published: boolean };
export type EditRule = {
  key: string;
  id: string | null;
  name: string;
  enabled: boolean;
  cond: Group;
  agentId: string;
  personaId: string;
  vars: VariableRow[];
  issues: RuleIssue[];
};

export function IssueBadges({ issues }: { issues: RuleIssue[] }) {
  if (issues.length === 0) return null;
  return (
    <ul className="flex flex-wrap gap-2">
      {issues.map((w, i) => (
        <li key={i}>
          <Badge tone={w.severity === "error" ? "danger" : "neutral"}>
            {w.severity === "error" ? "Error" : "Warning"}: {w.message}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

/** Published choices, plus the current one even if it is no longer published, so the select never misstates the rule. */
export function choicesFor(list: Choice[], current: string): Choice[] {
  return list.filter((c) => c.published || c.id === current);
}

type Props = {
  rule: EditRule;
  index: number;
  count: number;
  fields: RoutingField[];
  agents: Choice[];
  personas: Choice[];
  writable: boolean;
  errors: ApiIssue[];
  varErrors: Record<string, string>;
  onChange: (patch: Partial<EditRule>) => void;
  onMove: (to: number) => void;
  onDelete: () => void;
  /** True only while a rule's drag handle is being dragged, so text drops into inputs still work. */
  dropTarget: boolean;
  onDragStart: () => void;
  onDragEnd: () => void;
  onDrop: () => void;
  upRef?: Ref<HTMLButtonElement>;
  downRef?: Ref<HTMLButtonElement>;
};

export function RuleCard({ rule, index, count, fields, agents, personas, writable, errors, varErrors, onChange, onMove, onDelete, dropTarget, onDragStart, onDragEnd, onDrop, upRef, downRef }: Props) {
  const n = index + 1;
  const id = `rule-${rule.key}`;
  const base = ["rules", index];
  const at = (...rest: (string | number)[]) => issueFor([...base, ...rest], errors);
  const locs = conditionLocs(rule.cond);
  const issue = (path: string, part: "" | "field" | "op" | "value") => {
    const loc = locs.get(path);
    return loc ? at("conditions", ...loc, ...(part ? [part] : [])) : undefined;
  };
  const label = rule.name.trim() || "unnamed";
  const accepts = writable && dropTarget;
  const allow = (e: DragEvent) => {
    if (accepts) e.preventDefault();
  };

  return (
    <section aria-label={`Rule ${n}: ${label}`} className="flex flex-col gap-4 rounded-md border border-line bg-surface p-4" onDragOver={allow} onDrop={(e) => {
      if (!accepts) return;
      e.preventDefault();
      onDrop();
    }}>
      <div className="flex flex-wrap items-center gap-3">
        {writable && (
          <span
            role="img"
            aria-label={`Drag handle for rule ${n}`}
            aria-roledescription="sortable"
            draggable
            onDragStart={(e) => {
              e.dataTransfer?.setData("text/plain", rule.key);
              if (e.dataTransfer) e.dataTransfer.effectAllowed = "move";
              onDragStart();
            }}
            onDragEnd={onDragEnd}
            className="cursor-grab select-none rounded px-1 text-lg leading-none text-muted"
            title="Drag to reorder"
          >
            ⠿
          </span>
        )}
        <h3 className="text-base font-semibold">Rule {n}</h3>
        {writable && (
          <div className="ml-auto flex flex-wrap gap-2">
            <Button ref={upRef} variant="secondary" disabled={index === 0} onClick={() => onMove(index - 1)} aria-label={`Move up: ${label}`}>
              Move up
            </Button>
            <Button ref={downRef} variant="secondary" disabled={index === count - 1} onClick={() => onMove(index + 1)} aria-label={`Move down: ${label}`}>
              Move down
            </Button>
            <Button variant="danger" onClick={onDelete} aria-label={`Delete rule: ${label}`}>
              Delete rule
            </Button>
          </div>
        )}
      </div>
      <IssueBadges issues={rule.issues} />
      {at() && <p className="text-sm text-danger">{at()}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id={`${id}-name`} label="Name" value={rule.name} required maxLength={80} disabled={!writable} error={at("name")} onChange={(e) => onChange({ name: e.target.value })} />
        <label className="flex min-h-10 items-center gap-2 self-end text-sm font-medium">
          <input type="checkbox" checked={rule.enabled} disabled={!writable} onChange={(e) => onChange({ enabled: e.target.checked })} />
          Enabled
        </label>
      </div>
      <ConditionBuilder idPrefix={id} value={rule.cond} fields={fields} disabled={!writable} issue={issue} onChange={(cond) => onChange({ cond })} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Select id={`${id}-agent`} label="Agent" value={rule.agentId} disabled={!writable} error={at("agent_id")} onChange={(e) => onChange({ agentId: e.target.value })}>
          {!rule.agentId && <option value="">Choose an agent</option>}
          {choicesFor(agents, rule.agentId).map((a) => (
            <option key={a.id} value={a.id}>
              {a.published ? a.name : `${a.name} (not published)`}
            </option>
          ))}
        </Select>
        <Select id={`${id}-persona`} label="Persona" value={rule.personaId} disabled={!writable} error={at("persona_id")} onChange={(e) => onChange({ personaId: e.target.value })}>
          <option value="">The agent&rsquo;s default persona</option>
          {choicesFor(personas, rule.personaId).map((p) => (
            <option key={p.id} value={p.id}>
              {p.published ? p.name : `${p.name} (not published)`}
            </option>
          ))}
        </Select>
      </div>
      <fieldset className="flex flex-col gap-3">
        <legend className="text-sm font-semibold">Call variables</legend>
        {writable ? (
          <VariableRows idPrefix={`${id}-var`} rows={rule.vars} errors={varErrors} onChange={(vars) => onChange({ vars })} />
        ) : rule.vars.length === 0 ? (
          <p className="text-sm text-muted">None.</p>
        ) : (
          <ul className="text-sm">
            {rule.vars.map((v) => (
              <li key={v.id}>
                <code className="font-mono">{v.name}</code> = {v.value}
              </li>
            ))}
          </ul>
        )}
        {at("variables") && <p className="text-sm text-danger">{at("variables")}</p>}
      </fieldset>
    </section>
  );
}
