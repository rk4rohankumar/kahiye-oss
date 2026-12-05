import { describe, expect, it } from "vitest";
import { diffConfigs } from "@/lib/diff";

describe("diffConfigs", () => {
  it("diffConfigs reports added, removed and changed paths in order", () => {
    const before = { a: 1, b: { c: 2, d: 3 }, e: [1] };
    const after = { a: 2, b: { c: 2, x: 4 }, e: [1, 2] };
    expect(diffConfigs(before, after)).toEqual([
      { path: "a", kind: "changed", before: 1, after: 2 },
      { path: "b.d", kind: "removed", before: 3 },
      { path: "b.x", kind: "added", after: 4 },
      { path: "e.1", kind: "added", after: 2 },
    ]);
    expect(diffConfigs(before, before)).toEqual([]);
  });

  it("diffConfigs treats reordered arrays as changes by index", () => {
    expect(diffConfigs({ l: ["en-IN", "hi-IN"] }, { l: ["hi-IN", "en-IN"] })).toEqual([
      { path: "l.0", kind: "changed", before: "en-IN", after: "hi-IN" },
      { path: "l.1", kind: "changed", before: "hi-IN", after: "en-IN" },
    ]);
  });
});
