import type { components } from "@/lib/api/schema";

type Schemas = components["schemas"];
export type RoutingField = Schemas["RoutingField"];
export type ApiLeaf = Schemas["Leaf"];
export type Operator = ApiLeaf["op"];
export type Condition = Schemas["AllOf-Input"] | Schemas["AnyOf-Input"] | Schemas["NotOf-Input"] | ApiLeaf;
export type RuleIssue = Schemas["RuleIssue"];
export type RuleSetView = Schemas["RuleSetView"];
export type RuleSetRevision = Schemas["RuleSetRevision"];
export type PreviewRequest = Schemas["PreviewRequest"];
export type PreviewResponse = Schemas["PreviewResponse"];
export type ApiIssue = { loc: (string | number)[]; msg: string; type?: string };

/** `id` is a stable React key for an editor row; it never reaches the API. */
export type LeafNode = { kind: "leaf"; field: string; op: Operator; value: unknown; id?: string };
export type Group = { kind: "all" | "any"; negate: boolean; items: Node[]; id?: string };
export type Node = Group | LeafNode;

let nodeSeq = 0;
export const nodeId = () => `c${++nodeSeq}`;

export const MAX_DEPTH = 3;
export const MAX_LEAVES = 20;
export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export const NO_VALUE_OPS: readonly Operator[] = ["exists", "missing"];
export const LIST_OPS: readonly Operator[] = ["in", "not_in", "weekday_in"];
export const PAIR_OPS: readonly Operator[] = ["between", "time_between"];

const OPS_BY_TYPE: Record<RoutingField["type"], readonly Operator[]> = {
  string: ["eq", "neq", "in", "not_in", "exists", "missing", "contains", "starts_with"],
  number: ["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing"],
  boolean: ["eq", "neq", "exists", "missing"],
  enum: ["eq", "neq", "in", "not_in", "exists", "missing"],
  date: ["eq", "neq", "gt", "gte", "lt", "lte", "between", "exists", "missing"],
  time: ["time_between", "exists", "missing"],
  weekday: ["weekday_in"],
};

export const OP_LABELS: Record<Operator, string> = {
  eq: "is",
  neq: "is not",
  in: "is one of",
  not_in: "is none of",
  exists: "is present",
  missing: "is missing",
  gt: "is more than",
  gte: "is at least",
  lt: "is less than",
  lte: "is at most",
  between: "is between",
  contains: "contains",
  starts_with: "starts with",
  time_between: "is between times",
  weekday_in: "falls on",
};

/** The catalogue's operators that the editor knows how to edit for this field type. */
export function opsFor(field: RoutingField): Operator[] {
  return OPS_BY_TYPE[field.type].filter((op) => field.ops.includes(op));
}

export function defaultValue(field: RoutingField | undefined, op: Operator): unknown {
  if (NO_VALUE_OPS.includes(op)) return null;
  if (op === "time_between") return ["09:00", "17:00"];
  if (LIST_OPS.includes(op)) return [];
  if (op === "between") return field?.type === "number" ? [0, 0] : ["", ""];
  switch (field?.type) {
    case "boolean":
      return true;
    case "number":
      return 0;
    case "enum":
      return field.enum_values?.[0] ?? "";
    default:
      return "";
  }
}

export function newLeaf(field: RoutingField | undefined): LeafNode {
  const op = field ? (opsFor(field)[0] ?? "eq") : "eq";
  return { kind: "leaf", field: field?.field ?? "", op, value: defaultValue(field, op), id: nodeId() };
}

export function newGroup(items: Node[]): Group {
  return { kind: "any", negate: false, items, id: nodeId() };
}

const isLeaf = (c: Condition): c is ApiLeaf => "field" in c;

function nodeFromApi(c: Condition): Node {
  if (isLeaf(c)) return { kind: "leaf", field: c.field, op: c.op, value: c.value ?? null, id: nodeId() };
  if ("all" in c) return { kind: "all", negate: false, items: c.all.map(nodeFromApi), id: nodeId() };
  if ("any" in c) return { kind: "any", negate: false, items: c.any.map(nodeFromApi), id: nodeId() };
  const inner = c.not;
  if (!isLeaf(inner) && !("not" in inner)) return { ...(nodeFromApi(inner) as Group), negate: true };
  return { kind: "all", negate: true, items: [nodeFromApi(inner)], id: nodeId() };
}

/** A top-level leaf becomes a one-condition `all` group so the editor always edits a group. */
export function fromApi(c: Condition): Group {
  const node = nodeFromApi(c);
  return node.kind === "leaf" ? { kind: "all", negate: false, items: [node] } : node;
}

type Loc = (string | number)[];

function leafToApi(n: LeafNode): ApiLeaf {
  return NO_VALUE_OPS.includes(n.op) ? { field: n.field, op: n.op } : { field: n.field, op: n.op, value: n.value };
}

/**
 * Builds the API condition and records each editor node's API loc (keyed by its item-index path, e.g. "1.0").
 * Mirrors fromApi: a single-leaf, non-negated top `all` is a bare leaf; a negated group holding only a leaf
 * or another negated group is `{"not": item}`.
 */
function emit(node: Node, top: boolean, loc: Loc, path: string, locs: Map<string, Loc>): Condition {
  locs.set(path, loc);
  if (node.kind === "leaf") return leafToApi(node);
  const only = node.items.length === 1 ? node.items[0]! : undefined;
  const child = (n: Node, i: number, base: Loc) => emit(n, false, [...base, i], path ? `${path}.${i}` : String(i), locs);
  if (top && !node.negate && node.kind === "all" && only?.kind === "leaf") return emit(only, false, loc, "0", locs);
  if (node.negate && only && (only.kind === "leaf" || only.negate)) return { not: emit(only, false, [...loc, "not"], path ? `${path}.0` : "0", locs) };
  const base = node.negate ? [...loc, "not", node.kind] : [...loc, node.kind];
  const items = node.items.map((n, i) => child(n, i, base));
  const inner = (node.kind === "all" ? { all: items } : { any: items }) as Condition;
  return node.negate ? { not: inner } : inner;
}

export function toApi(g: Group): Condition {
  return emit(g, true, [], "", new Map());
}

/** Editor node path ("" for the top group, "1.0" for item 0 of item 1) → its loc under `conditions` in the API. */
export function conditionLocs(g: Group): Map<string, Loc> {
  const locs = new Map<string, Loc>();
  emit(g, true, [], "", locs);
  return locs;
}

function apiDepth(c: Condition): number {
  if (isLeaf(c)) return 1;
  if ("not" in c) return 1 + apiDepth(c.not);
  const items = "all" in c ? c.all : c.any;
  return 1 + Math.max(0, ...items.map(apiDepth));
}

/** The API's depth of what this group saves as: `not` counts as a level, and a lone top leaf is depth 1. */
export function depth(g: Group): number {
  return apiDepth(toApi(g));
}

export function leafCount(g: Node): number {
  return g.kind === "leaf" ? 1 : g.items.reduce((n, item) => n + leafCount(item), 0);
}

export function move<T>(list: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) return list;
  const next = [...list];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item!);
  return next;
}

const sameLoc = (a: Loc, b: Loc) => a.length === b.length && a.every((x, i) => String(x) === String(b[i]));

export function stripBody(loc: Loc): Loc {
  return loc[0] === "body" ? loc.slice(1) : loc;
}

/** The message of the first API issue at exactly `loc` (given without the leading "body"). */
export function issueFor(loc: Loc, errors: readonly ApiIssue[] | undefined): string | undefined {
  return errors?.find((e) => sameLoc(stripBody(e.loc), loc))?.msg;
}

export type SimulatorForm = { direction: "inbound" | "outbound"; numberId: string; phone: string; at: string; liveLookup: boolean };

/** The simulator sends our number and the other party's phone; the server fills in our number's side. */
export function simulatorBody(form: SimulatorForm): PreviewRequest {
  const phone = form.phone.trim();
  const party = phone ? (form.direction === "inbound" ? { from_e164: phone } : { to_e164: phone }) : {};
  return {
    direction: form.direction,
    phone_number_id: form.numberId,
    ...party,
    ...(form.at ? { at: new Date(form.at).toISOString() } : {}),
    live_lookup: form.liveLookup,
    draft: false,
    variables: {},
  };
}
