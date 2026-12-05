import { randomBytes } from "node:crypto";
import type { APIRequestContext, APIResponse } from "@playwright/test";
import { apiAs, STATE, tenantIdOf } from "./stack.ts";

/**
 * Prerequisites a journey sets up for itself through the API, so every spec runs alone, in any order and on a kept
 * stack that earlier runs already filled. Names, keys and phones carry a per-run id so nothing collides with old data.
 */

export type AttributeDef = { key: string; type: string; enum_values?: string[] | null; label: string };
export type Condition = Record<string, unknown>;
export type RuleIn = { name: string; conditions: Condition; agent_id: string; enabled?: boolean };
type Agent = { id: string; slug: string; draft_config: Record<string, unknown>; current_version_id: string | null; revision: number };
type RuleSet = { ruleset_version: number; default_agent_id: string; rules: (RuleIn & { id?: string | null; persona_id?: string | null; variables: Record<string, unknown> })[] };

/** Lowercase letters and digits, unique per call: safe in attribute keys and rule names. */
export const runId = () => `${Date.now().toString(36)}${randomBytes(2).toString("hex")}`;

export async function ok<T>(response: APIResponse, what: string): Promise<T> {
  if (!response.ok()) throw new Error(`${what}: ${response.status()} ${await response.text()}`);
  return (await response.json()) as T;
}

/** The journey tenant's owner, scoped to the tenant; dispose it when done. */
export async function ownerApi(): Promise<APIRequestContext> {
  const session = await apiAs(STATE.owner);
  try {
    return await apiAs(STATE.owner, await tenantIdOf(session));
  } finally {
    await session.dispose();
  }
}

/** Adds the attribute unless a definition with its key exists; returns the key. */
export async function ensureAttribute(api: APIRequestContext, def: AttributeDef): Promise<string> {
  const defs = await ok<AttributeDef[]>(await api.get("/api/v1/contact-attributes"), "list attributes");
  if (!defs.some((d) => d.key === def.key)) await ok(await api.put("/api/v1/contact-attributes", { data: [...defs, def] }), `declare ${def.key}`);
  return def.key;
}

/** The published journey_agent (the builder journey makes it; otherwise a copy of the starter agent, inbound). */
export async function ensureJourneyAgent(api: APIRequestContext): Promise<string> {
  const agents = await ok<Agent[]>(await api.get("/api/v1/agents"), "list agents");
  let agent = agents.find((a) => a.slug === "journey_agent");
  if (agent?.current_version_id) return agent.id;
  if (!agent) {
    const starter = agents.find((a) => a.slug === "starter");
    if (!starter) throw new Error("no starter agent");
    const data = { slug: "journey_agent", name: "Journey Agent", config: { ...starter.draft_config, directions: ["inbound"] } };
    agent = await ok<Agent>(await api.post("/api/v1/agents", { data }), "create agent");
  }
  await ok(await api.post(`/api/v1/agents/${agent.id}/publish`, { headers: { "If-Match": String(agent.revision) } }), "publish agent");
  return agent.id;
}

/** Appends rules after the saved ones, keeping the default agent; returns the default agent id. */
export async function appendRules(api: APIRequestContext, rules: RuleIn[]): Promise<string> {
  const current = await ok<RuleSet>(await api.get("/api/v1/routing/rules"), "read rules");
  const kept = current.rules.map(({ id, name, enabled, conditions, agent_id, persona_id, variables }) => ({ id, name, enabled, conditions, agent_id, persona_id, variables }));
  const added = rules.map((r) => ({ enabled: true, persona_id: null, variables: {}, ...r }));
  const data = { default_agent_id: current.default_agent_id, rules: [...kept, ...added] };
  await ok(await api.put("/api/v1/routing/rules", { data, headers: { "If-Match": String(current.ruleset_version) } }), "save rules");
  return current.default_agent_id;
}

/** `count` placeholder phones in +9190000000[20-89] that no contact has yet. */
export async function freshPhones(api: APIRequestContext, count: number): Promise<string[]> {
  const candidates = Array.from({ length: 70 }, (_, i) => `+9190000000${20 + i}`).sort(() => Math.random() - 0.5);
  const found: string[] = [];
  for (const phone of candidates) {
    const page = await ok<{ items: unknown[] }>(await api.get("/api/v1/contacts", { params: { phone } }), "search contacts");
    if (page.items.length === 0) found.push(phone);
    if (found.length === count) return found;
  }
  throw new Error("no unused placeholder phones left; tear the stack down with yarn e2e:down");
}

export async function upsertContacts(api: APIRequestContext, contacts: { phone: string; name: string; attributes: Record<string, unknown> }[]) {
  const report = await ok<{ rejected: number; issues: unknown[] }>(await api.post("/api/v1/contacts:bulkUpsert", { data: { contacts } }), "upload contacts");
  if (report.rejected) throw new Error(`contacts rejected: ${JSON.stringify(report.issues)}`);
}
