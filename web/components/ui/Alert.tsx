import type { ReactNode } from "react";

const TONES = {
  error: "border-danger text-danger",
  info: "border-edge text-ink",
  ok: "border-ok text-ok",
  warn: "border-warn text-warn",
} as const;

export function Alert({ tone = "info", children }: { tone?: keyof typeof TONES; children: ReactNode }) {
  return (
    <div role={tone === "error" ? "alert" : "status"} className={`rounded-md border bg-surface px-4 py-3 text-sm ${TONES[tone]}`}>
      {children}
    </div>
  );
}
