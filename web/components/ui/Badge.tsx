import type { ReactNode } from "react";

const TONES = {
  neutral: "border-edge text-muted",
  accent: "border-accent text-accent",
  ok: "border-ok text-ok",
  danger: "border-danger text-danger",
} as const;

export function Badge({ tone = "neutral", children }: { tone?: keyof typeof TONES; children: ReactNode }) {
  return <span className={`inline-block rounded border bg-surface px-2 py-0.5 text-xs font-medium ${TONES[tone]}`}>{children}</span>;
}
