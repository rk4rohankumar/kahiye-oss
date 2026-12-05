import { readFileSync } from "node:fs";
import { API_LOG } from "./stack.ts";

const PATHS = { invite: "/invite/", reset: "/reset/" } as const;

/** The link in the newest console email of this kind sent to `to`, read from the api's captured stdout. */
export function findLink(log: string, to: string, kind: keyof typeof PATHS): string | null {
  const emails = log.split(/^From: /m).slice(1);
  for (const email of emails.reverse()) {
    const recipient = /^To: (.+)$/m.exec(email)?.[1]?.trim().toLowerCase();
    if (recipient !== to.toLowerCase()) continue;
    const link = new RegExp(`https?://\\S+${PATHS[kind]}[A-Za-z0-9_-]+`).exec(email)?.[0];
    if (link) return link;
  }
  return null;
}

export async function lastLink(to: string, kind: "invite" | "reset"): Promise<string> {
  const until = Date.now() + 5_000;
  for (;;) {
    const log = readFileSync(API_LOG, "utf8");
    const link = findLink(log, to, kind);
    if (link) return link;
    if (Date.now() > until) throw new Error(`no ${kind} email to ${to} in ${API_LOG}`);
    await new Promise((r) => setTimeout(r, 200));
  }
}

