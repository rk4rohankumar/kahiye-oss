import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  conditionLocs,
  depth,
  fromApi,
  issueFor,
  leafCount,
  move,
  opsFor,
  simulatorBody,
  toApi,
  type Condition,
  type Group,
  type RoutingField,
} from "@/lib/routing";

type Vector = { name: string; condition: Condition; depth: number; leaves: number; valid: boolean };
const VECTORS = (JSON.parse(readFileSync(new URL("../../../contracts/routing/condition-vectors.json", import.meta.url), "utf8")) as { vectors: Vector[] }).vectors;

const SPEC: Condition = {
  all: [
    { field: "call.direction", op: "eq", value: "inbound" },
    { field: "callee.attributes.segment", op: "eq", value: "premium" },
  ],
};
const leaf = (n: number) => ({ kind: "leaf" as const, field: "contact.calls_count", op: "eq" as const, value: n });

describe("routing lib", () => {
  it("round-trips the spec example through fromApi/toApi", () => {
    const g = fromApi(SPEC);
    expect(g).toMatchObject({
      kind: "all",
      negate: false,
      items: [
        { kind: "leaf", field: "call.direction", op: "eq", value: "inbound" },
        { kind: "leaf", field: "callee.attributes.segment", op: "eq", value: "premium" },
      ],
    });
    expect(toApi(g)).toEqual(SPEC);
  });

  it.each(VECTORS.map((v) => [v.name, v] as const))("agrees with the server on vector %s", (_, v) => {
    const g = fromApi(v.condition);
    expect(toApi(g)).toEqual(v.condition);
    expect(depth(g)).toBe(v.depth);
    expect(leafCount(g)).toBe(v.leaves);
    expect(depth(g) <= 3 && leafCount(g) <= 20).toBe(v.valid);
  });

  it("gives every editor row a distinct id that never reaches the API", () => {
    const g = fromApi(SPEC);
    const ids = g.items.map((n) => n.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids.every(Boolean)).toBe(true);
    expect(JSON.stringify(toApi(g))).not.toMatch(/"id"/);
  });

  it("wraps a top leaf in all and unwraps it again", () => {
    const top = { field: "callee.found", op: "exists" } as const;
    expect(fromApi(top)).toMatchObject({ kind: "all", negate: false, items: [{ kind: "leaf", field: "callee.found", op: "exists", value: null }] });
    expect(toApi(fromApi(top))).toEqual(top);
    expect(toApi(fromApi({ all: [top] }))).toEqual(top);
  });

  it("caps nesting at depth 3 and 20 conditions", () => {
    const nested: Group = { kind: "all", negate: false, items: [leaf(1), { kind: "any", negate: false, items: [leaf(2), leaf(3)] }] };
    expect(depth(nested)).toBe(3);
    expect(depth({ ...nested, items: [leaf(1), { kind: "any", negate: true, items: [leaf(2), leaf(3)] }] })).toBe(4);
    expect(depth({ kind: "all", negate: true, items: [leaf(1), leaf(2)] })).toBe(3);
    const many: Group = { kind: "any", negate: false, items: Array.from({ length: 21 }, (_, i) => leaf(i)) };
    expect(leafCount(many)).toBe(21);
  });

  it("offers only number operators for a number field", () => {
    const field: RoutingField = { field: "contact.calls_count", type: "number", label: "Calls so far", ops: ["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing", "contains"] };
    expect(opsFor(field)).toEqual(["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing"]);
    expect(opsFor({ field: "call.weekday", type: "weekday", label: "Weekday", ops: ["weekday_in"], enum_values: ["mon"] })).toEqual(["weekday_in"]);
  });

  it("moves an item and leaves the input alone", () => {
    const list = ["a", "b", "c"];
    expect(move(list, 0, 1)).toEqual(["b", "a", "c"]);
    expect(move(list, 2, 0)).toEqual(["c", "a", "b"]);
    expect(move(list, 0, 5)).toEqual(list);
    expect(list).toEqual(["a", "b", "c"]);
  });

  it("maps api locs onto rules and conditions", () => {
    const errors = [
      { loc: ["body", "rules", 1, "name"], msg: "dup", type: "duplicate_rule_name" },
      { loc: ["body", "rules", 0, "conditions", "any", 1, "value"], msg: "bad", type: "value_type" },
    ];
    expect(issueFor(["rules", 1, "name"], errors)).toBe("dup");
    expect(issueFor(["rules", 0, "name"], errors)).toBeUndefined();
    const g: Group = { kind: "any", negate: false, items: [leaf(1), leaf(2)] };
    const locs = conditionLocs(g);
    expect(issueFor(["rules", 0, "conditions", ...locs.get("1")!, "value"], errors)).toBe("bad");
    expect(conditionLocs({ kind: "all", negate: false, items: [leaf(1)] }).get("0")).toEqual([]);
    expect(conditionLocs({ kind: "all", negate: true, items: [leaf(1), leaf(2)] }).get("1")).toEqual(["not", "all", 1]);
  });

  it("builds the simulator body with the other party's phone", () => {
    const base = { numberId: "n1", phone: " +919000000001 ", at: "", liveLookup: false };
    expect(simulatorBody({ ...base, direction: "inbound" })).toEqual({ direction: "inbound", phone_number_id: "n1", from_e164: "+919000000001", live_lookup: false, draft: false, variables: {} });
    const out = simulatorBody({ ...base, direction: "outbound", at: "2026-10-25T09:30", liveLookup: true });
    expect(out).toMatchObject({ direction: "outbound", phone_number_id: "n1", to_e164: "+919000000001", live_lookup: true, at: new Date("2026-10-25T09:30").toISOString() });
    expect(out).not.toHaveProperty("from_e164");
    expect(simulatorBody({ ...base, phone: "", direction: "inbound" })).not.toHaveProperty("from_e164");
  });
});
