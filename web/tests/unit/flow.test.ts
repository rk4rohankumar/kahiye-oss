import { describe, expect, it } from "vitest";
import { danglingExits, flowErrors, flowToGraph, type AgentFlow } from "@/lib/flow";

const FLOW: AgentFlow = {
  initial: "greet",
  nodes: {
    greet: { instructions: "Greet", exits: [{ name: "qualified", description: "ok", to: "book" }, { name: "stop", description: "no", to: "take_message" }] },
    book: { instructions: "Book", exits: [{ name: "done", description: "d", to: "wrap" }] },
    wrap: { instructions: "Wrap" },
  },
};

describe("flow graph", () => {
  it("graph has one node per step plus take_message when targeted", () => {
    const { nodes } = flowToGraph(FLOW);
    expect(nodes.map((n) => n.id).sort()).toEqual(["book", "greet", "take_message", "wrap"]);
    expect(nodes.find((n) => n.id === "take_message")?.platform).toBe(true);
    const plain = flowToGraph({ initial: "a", nodes: { a: { instructions: "x" } } });
    expect(plain.nodes.map((n) => n.id)).toEqual(["a"]);
  });

  it("edges carry exit names and initial is flagged", () => {
    const { nodes, edges } = flowToGraph(FLOW);
    expect(edges.map((e) => [e.source, e.target, e.label])).toEqual([
      ["greet", "book", "qualified"],
      ["greet", "take_message", "stop"],
      ["book", "wrap", "done"],
    ]);
    expect(new Set(edges.map((e) => e.id)).size).toBe(3);
    expect(nodes.filter((n) => n.initial).map((n) => n.id)).toEqual(["greet"]);
  });

  it("danglingExits lists exits pointing at removed steps", () => {
    expect(danglingExits(FLOW)).toEqual([]);
    const broken = { ...FLOW, nodes: { ...FLOW.nodes, book: { instructions: "Book", exits: [{ name: "done", description: "d", to: "gone" }] } } };
    expect(danglingExits(broken)).toEqual(["book.done"]);
    expect(flowToGraph(broken).edges.some((e) => e.target === "gone")).toBe(false);
  });

  it("layout places the initial step at depth 0", () => {
    const { nodes } = flowToGraph(FLOW);
    const at = (id: string) => nodes.find((n) => n.id === id)!;
    expect(at("greet").position).toEqual({ x: 0, y: 0 });
    expect(at("book").position.x).toBe(220);
    expect(at("wrap").position.x).toBe(440);
    expect(at("take_message").position.x).toBe(220);
    expect(at("take_message").position.y).not.toBe(at("book").position.y);
  });
});

describe("flowErrors", () => {
  it("rejects exit names that are not identifiers", () => {
    const flow = { initial: "a", nodes: { a: { instructions: "x", exits: [{ name: "", description: "", to: "take_message" }] } } };
    expect(flowErrors(flow).some((e) => /exit name/i.test(e))).toBe(true);
  });
});
