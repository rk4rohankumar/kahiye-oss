"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import {
  defaultValue,
  depth,
  LIST_OPS,
  leafCount,
  MAX_DEPTH,
  MAX_LEAVES,
  NO_VALUE_OPS,
  newGroup,
  newLeaf,
  OP_LABELS,
  opsFor,
  WEEKDAYS,
  type Group,
  type LeafNode,
  type Node,
  type Operator,
  type RoutingField,
} from "@/lib/routing";

type Part = "" | "field" | "op" | "value";
type Props = {
  idPrefix: string;
  value: Group;
  onChange: (next: Group) => void;
  fields: RoutingField[];
  disabled?: boolean;
  /** The API issue for the node at `path` ("" is the top group, "1.0" item 0 of item 1), optionally for one of its parts. */
  issue: (path: string, part: Part) => string | undefined;
};

const DAY_LABELS: Record<(typeof WEEKDAYS)[number], string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };

const toPath = (path: string): number[] => (path ? path.split(".").map(Number) : []);
const childPath = (path: string, i: number) => (path ? `${path}.${i}` : String(i));
const display = (path: string) => toPath(path).map((n) => n + 1).join(".");

function update(node: Node, path: number[], fn: (n: Node) => Node | null): Node | null {
  if (path.length === 0) return fn(node);
  if (node.kind === "leaf") return node;
  const [i, ...rest] = path;
  const items = node.items.flatMap((child, j) => {
    if (j !== i) return [child];
    const next = update(child, rest, fn);
    return next && (next.kind === "leaf" || next.items.length > 0) ? [next] : [];
  });
  return { ...node, items };
}

function updateAt(root: Group, path: string, fn: (n: Node) => Node | null): Group {
  return (update(root, toPath(path), fn) as Group | null) ?? root;
}

const numeric = (raw: string): number | string => (raw.trim() === "" || Number.isNaN(Number(raw)) ? raw : Number(raw));
const text = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : "");

/** A comma-separated list input that keeps what was typed while it still parses to the same list. */
function ListInput({ id, value, number, onChange, disabled, error }: { id: string; value: unknown; number: boolean; onChange: (v: unknown[]) => void; disabled?: boolean; error?: string }) {
  const list = Array.isArray(value) ? value : [];
  const parse = (raw: string) => raw.split(",").map((s) => s.trim()).filter(Boolean).map((s) => (number ? numeric(s) : s));
  const [raw, setRaw] = useState(() => list.join(", "));
  const shown = JSON.stringify(parse(raw)) === JSON.stringify(list) ? raw : list.join(", ");
  return (
    <Field
      id={id}
      label="Values"
      hint="Separate values with commas"
      value={shown}
      disabled={disabled}
      error={error}
      onChange={(e) => {
        setRaw(e.target.value);
        onChange(parse(e.target.value));
      }}
    />
  );
}

function ValueInput({ id, leaf, field, onChange, disabled, error }: { id: string; leaf: LeafNode; field: RoutingField | undefined; onChange: (v: unknown) => void; disabled?: boolean; error?: string }) {
  const { op, value } = leaf;
  if (NO_VALUE_OPS.includes(op)) return null;
  const type = field?.type ?? "string";
  if (op === "weekday_in") {
    const days = Array.isArray(value) ? (value as string[]) : [];
    return (
      <fieldset className="flex flex-col gap-1" aria-describedby={error ? `${id}-error` : undefined}>
        <legend className="text-sm font-medium">Days</legend>
        <div className="flex flex-wrap gap-x-4">
          {WEEKDAYS.map((d) => (
            <label key={d} className="flex min-h-10 items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={days.includes(d)}
                disabled={disabled}
                onChange={(e) => onChange(e.target.checked ? WEEKDAYS.filter((x) => x === d || days.includes(x)) : days.filter((x) => x !== d))}
              />
              {DAY_LABELS[d]}
            </label>
          ))}
        </div>
        {error && (
          <p id={`${id}-error`} className="text-sm text-danger">
            {error}
          </p>
        )}
      </fieldset>
    );
  }
  if (LIST_OPS.includes(op)) {
    if (field?.enum_values) {
      const chosen = Array.isArray(value) ? value.map(String) : [];
      return (
        <Select
          id={id}
          label="Values"
          multiple
          value={chosen}
          disabled={disabled}
          error={error}
          onChange={(e) => onChange(Array.from(e.target.selectedOptions, (o) => o.value))}
        >
          {field.enum_values.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
      );
    }
    return <ListInput id={id} value={value} number={type === "number"} onChange={onChange} disabled={disabled} error={error} />;
  }
  if (op === "between" || op === "time_between") {
    const pair = Array.isArray(value) ? value : ["", ""];
    const kind = op === "time_between" ? "time" : type === "date" ? "date" : "number";
    const set = (i: number, raw: string) => {
      const next = [...pair];
      next[i] = kind === "number" ? numeric(raw) : raw;
      onChange(next);
    };
    return (
      <div className="flex flex-wrap gap-3">
        <Field id={`${id}-from`} label="From" type={kind} value={text(pair[0])} disabled={disabled} error={error} onChange={(e) => set(0, e.target.value)} />
        <Field id={`${id}-to`} label="To" type={kind} value={text(pair[1])} disabled={disabled} aria-invalid={error ? true : undefined} onChange={(e) => set(1, e.target.value)} />
      </div>
    );
  }
  if (type === "boolean") {
    return (
      <Select id={id} label="Value" value={String(value)} disabled={disabled} error={error} onChange={(e) => onChange(e.target.value === "true")}>
        <option value="true">Yes</option>
        <option value="false">No</option>
      </Select>
    );
  }
  if (field?.enum_values) {
    const known = field.enum_values.includes(String(value));
    return (
      <Select id={id} label="Value" value={String(value ?? "")} disabled={disabled} error={error} onChange={(e) => onChange(e.target.value)}>
        {!known && <option value={String(value ?? "")}>{String(value ?? "") || "Choose a value"}</option>}
        {field.enum_values.map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </Select>
    );
  }
  const kind = type === "number" ? "number" : type === "date" ? "date" : "text";
  return (
    <Field
      id={id}
      label="Value"
      type={kind}
      value={text(value)}
      disabled={disabled}
      error={error}
      onChange={(e) => onChange(kind === "number" ? numeric(e.target.value) : e.target.value)}
    />
  );
}

type Ctx = {
  root: Group;
  onChange: (next: Group) => void;
  fields: RoutingField[];
  byName: Map<string, RoutingField>;
  disabled?: boolean;
  issue: Props["issue"];
  idPrefix: string;
};

const idOf = (ctx: Ctx, path: string) => `${ctx.idPrefix}-c${path ? `-${path.replace(/\./g, "-")}` : ""}`;
const starter = (ctx: Ctx) => newLeaf(ctx.byName.get("call.direction") ?? ctx.fields[0]);
const set = (ctx: Ctx, path: string, fn: (n: Node) => Node | null) => ctx.onChange(updateAt(ctx.root, path, fn));
const append = (ctx: Ctx, path: string, node: Node) => updateAt(ctx.root, path, (n) => (n.kind === "leaf" ? n : { ...n, items: [...n.items, node] }));
/** Removing a node must leave the rule at least one condition, also when it empties the only nested group. */
const removable = (ctx: Ctx, path: string) => leafCount(updateAt(ctx.root, path, () => null)) > 0;
const sameShape = (a: Operator, b: Operator) =>
  NO_VALUE_OPS.includes(a) === NO_VALUE_OPS.includes(b) && LIST_OPS.includes(a) === LIST_OPS.includes(b) && (a === "between") === (b === "between");

function LeafRow({ ctx, leaf, path }: { ctx: Ctx; leaf: LeafNode; path: string }) {
  const { byName, fields, disabled, issue } = ctx;
  const id = idOf(ctx, path);
  const field = byName.get(leaf.field);
  const allowed = field ? opsFor(field) : [];
  // A stored operator the field no longer allows is still shown, flagged, so the select never misstates the rule.
  const ops = allowed.includes(leaf.op) ? allowed : [leaf.op, ...allowed];
  const changeField = (name: string) => {
    const f = byName.get(name);
    const sameType = f !== undefined && field !== undefined && f.type === field.type && !f.enum_values && !field.enum_values;
    const op: Operator = f ? (sameType ? leaf.op : (opsFor(f)[0] ?? "eq")) : leaf.op;
    set(ctx, path, () => ({ ...leaf, field: name, op, value: sameType ? leaf.value : defaultValue(f, op) }));
  };
  const changeOp = (op: Operator) => set(ctx, path, () => ({ ...leaf, op, value: sameShape(op, leaf.op) ? leaf.value : defaultValue(field, op) }));
  return (
    <fieldset className="flex flex-col gap-2 rounded-md border border-line p-3">
      <legend className="px-1 text-sm font-medium">Condition {display(path)}</legend>
      <div className="flex flex-wrap items-start gap-3">
        <Select id={`${id}-field`} label="Field" value={leaf.field} disabled={disabled} error={issue(path, "field")} onChange={(e) => changeField(e.target.value)}>
          {!field && <option value={leaf.field}>{leaf.field || "Choose a field"} (unknown)</option>}
          {fields.map((f) => (
            <option key={f.field} value={f.field}>
              {f.label}
            </option>
          ))}
        </Select>
        <Select id={`${id}-op`} label="Operator" value={leaf.op} disabled={disabled} error={issue(path, "op")} onChange={(e) => changeOp(e.target.value as Operator)}>
          {ops.map((op) => (
            <option key={op} value={op}>
              {allowed.includes(op) || !field ? OP_LABELS[op] : `${OP_LABELS[op]} (not allowed for this field)`}
            </option>
          ))}
        </Select>
        <ValueInput id={`${id}-value`} leaf={leaf} field={field} disabled={disabled} error={issue(path, "value")} onChange={(v) => set(ctx, path, () => ({ ...leaf, value: v }))} />
        {!disabled && removable(ctx, path) && (
          <Button variant="secondary" className="mt-6" aria-label="Remove condition" onClick={() => set(ctx, path, () => null)}>
            Remove
          </Button>
        )}
      </div>
      {issue(path, "") && <p className="text-sm text-danger">{issue(path, "")}</p>}
    </fieldset>
  );
}

function GroupBox({ ctx, group, path }: { ctx: Ctx; group: Group; path: string }) {
  const { disabled, issue, root } = ctx;
  const id = idOf(ctx, path);
  const top = path === "";
  const leaves = leafCount(root);
  const canGroup = depth(append(ctx, path, newGroup([starter(ctx)]))) <= MAX_DEPTH;
  const canNegate = group.negate || depth(updateAt(root, path, (n) => ({ ...(n as Group), negate: true }))) <= MAX_DEPTH;
  return (
    <fieldset className={`flex flex-col gap-3 ${top ? "" : "rounded-md border border-edge p-3"}`}>
      <legend className={top ? "text-sm font-semibold" : "px-1 text-sm font-medium"}>{top ? "Conditions" : `Group ${display(path)}`}</legend>
      <div className="flex flex-wrap items-end gap-4">
        <Select id={`${id}-kind`} label="Match" value={group.kind} disabled={disabled} onChange={(e) => set(ctx, path, (n) => ({ ...(n as Group), kind: e.target.value as Group["kind"] }))}>
          <option value="all">All of these</option>
          <option value="any">Any of these</option>
        </Select>
        <label className="flex min-h-10 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={group.negate}
            disabled={disabled || !canNegate}
            aria-describedby={`${id}-not-hint`}
            onChange={(e) => set(ctx, path, (n) => ({ ...(n as Group), negate: e.target.checked }))}
          />
          Not
        </label>
        <span id={`${id}-not-hint`} className="pb-2 text-sm text-muted">
          {canNegate ? "Matches when this group does not." : "Not adds a nesting level, and this group is at the limit."}
        </span>
      </div>
      {issue(path, "") && <p className="text-sm text-danger">{issue(path, "")}</p>}
      {group.items.map((item, i) =>
        item.kind === "leaf" ? (
          <LeafRow key={item.id ?? i} ctx={ctx} leaf={item} path={childPath(path, i)} />
        ) : (
          <GroupBox key={item.id ?? i} ctx={ctx} group={item} path={childPath(path, i)} />
        ),
      )}
      {!disabled && (
        <div className="flex flex-wrap gap-3">
          <Button variant="secondary" disabled={leaves >= MAX_LEAVES} onClick={() => ctx.onChange(append(ctx, path, starter(ctx)))}>
            Add condition
          </Button>
          {canGroup && (
            <Button variant="secondary" disabled={leaves >= MAX_LEAVES} onClick={() => ctx.onChange(append(ctx, path, newGroup([starter(ctx)])))}>
              Add group
            </Button>
          )}
          {!top && removable(ctx, path) && (
            <Button variant="secondary" aria-label="Remove group" onClick={() => set(ctx, path, () => null)}>
              Remove
            </Button>
          )}
        </div>
      )}
      {top && leaves >= MAX_LEAVES && <p className="text-sm text-muted">A rule can have at most {MAX_LEAVES} conditions.</p>}
    </fieldset>
  );
}

export function ConditionBuilder({ idPrefix, value, onChange, fields, disabled, issue }: Props) {
  const ctx: Ctx = { root: value, onChange, fields, byName: new Map(fields.map((f) => [f.field, f])), disabled, issue, idPrefix };
  return <GroupBox ctx={ctx} group={value} path="" />;
}
