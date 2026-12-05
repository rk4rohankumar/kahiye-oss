export const CATEGORIES = ["performance", "accessibility", "best-practices", "seo"] as const;

type Lhr = {
  finalDisplayedUrl: string;
  categories: Record<string, { score: number | null; auditRefs: { id: string; weight: number }[] } | undefined>;
  audits: Record<string, { score: number | null; displayValue?: string }>;
};

/** Gate: A11y, Best Practices and SEO at 100, Performance at least 95, measured on the page that was asked for. */
export function verdict(lhr: Lhr, path: string): { ok: boolean; line: string; reasons: string[] } {
  const score = Object.fromEntries(CATEGORIES.map((c) => [c, lhr.categories[c]?.score ?? 0])) as Record<(typeof CATEGORIES)[number], number>;
  const reasons: string[] = [];
  const measured = new URL(lhr.finalDisplayedUrl).pathname;
  if (measured !== path) reasons.push(`measured ${measured}, not ${path}`);
  for (const c of CATEGORIES) {
    const floor = c === "performance" ? 0.95 : 1;
    if (score[c] >= floor) continue;
    for (const ref of lhr.categories[c]?.auditRefs ?? []) {
      const audit = lhr.audits[ref.id];
      if (ref.weight > 0 && audit && audit.score !== null && audit.score < 1) reasons.push(`${c}: ${ref.id} (${audit.score}) ${audit.displayValue ?? ""}`.trim());
    }
    reasons.push(`${c} ${Math.round(score[c] * 100)} is below ${floor * 100}`);
  }
  const line = CATEGORIES.map((c) => `${c} ${Math.round(score[c] * 100)}`).join("  ");
  return { ok: reasons.length === 0, line, reasons };
}
