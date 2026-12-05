import { describe, expect, it } from "vitest";
import { verdict } from "../../scripts/lighthouse-gate.ts";

const lhr = (finalDisplayedUrl: string, scores: Partial<Record<string, number>> = {}) => ({
  finalDisplayedUrl,
  categories: Object.fromEntries(
    ["performance", "accessibility", "best-practices", "seo"].map((c) => [c, { score: scores[c] ?? 1, auditRefs: [] }]),
  ),
  audits: {},
});

describe("lighthouse gate", () => {
  it("passes the requested page at the gate", () => {
    expect(verdict(lhr("http://localhost:5000/acme/agents", { performance: 0.95 }), "/acme/agents").ok).toBe(true);
  });

  it("fails a page that redirected somewhere else, even with perfect scores", () => {
    const result = verdict(lhr("http://localhost:5000/login?next=%2Facme%2Fagents"), "/acme/agents");
    expect(result.ok).toBe(false);
    expect(result.reasons.join(" ")).toMatch(/measured \/login/);
  });

  it("fails below the gate", () => {
    expect(verdict(lhr("http://localhost:5000/acme/agents", { performance: 0.94 }), "/acme/agents").ok).toBe(false);
    expect(verdict(lhr("http://localhost:5000/acme/agents", { seo: 0.99 }), "/acme/agents").ok).toBe(false);
  });
});
