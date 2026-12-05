export const TAKE_MESSAGE = "take_message";
export const RESERVED_STEPS = ["main", "verify_identity", TAKE_MESSAGE];
export const STEP_TOOLS = ["transfer_to_human", "switch_language", "schedule_callback", "send_link"] as const;

export type FlowExit = { name: string; description: string; to: string; requires_fields?: string[] };
export type FlowStep = { instructions: string; tools?: string[]; fields?: string[]; exits?: FlowExit[]; context_strategy?: "append" | "summarize" };
export type AgentFlow = { initial: string; nodes: Record<string, FlowStep> };

export type GraphNode = { id: string; label: string; initial: boolean; platform: boolean; position: { x: number; y: number } };
export type GraphEdge = { id: string; source: string; target: string; label: string };

const COLUMN = 220;
const ROW = 120;

const exitsOf = (step: FlowStep | undefined) => step?.exits ?? [];
const known = (flow: AgentFlow, id: string) => Object.hasOwn(flow.nodes, id) || id === TAKE_MESSAGE;

export function danglingExits(flow: AgentFlow): string[] {
  return Object.entries(flow.nodes).flatMap(([id, step]) => exitsOf(step).filter((x) => !known(flow, x.to)).map((x) => `${id}.${x.name}`));
}

export function flowToGraph(flow: AgentFlow): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const ids = Object.keys(flow.nodes);
  const edges: GraphEdge[] = ids.flatMap((id) =>
    exitsOf(flow.nodes[id])
      .map((x, i) => ({ id: `${id}:${i}`, source: id, target: x.to, label: x.name }))
      .filter((e) => known(flow, e.target)),
  );
  const platform = edges.some((e) => e.target === TAKE_MESSAGE);
  const all = platform ? [...ids, TAKE_MESSAGE] : ids;

  const depth = new Map<string, number>();
  const visit = (start: string) => {
    depth.set(start, depth.get(start) ?? 0);
    const queue = [start];
    for (let head = 0; head < queue.length; head++) {
      const from = queue[head]!;
      for (const e of edges) {
        if (e.source === from && !depth.has(e.target)) {
          depth.set(e.target, depth.get(from)! + 1);
          queue.push(e.target);
        }
      }
    }
  };
  if (Object.hasOwn(flow.nodes, flow.initial)) visit(flow.initial);
  for (const id of all) if (!depth.has(id)) visit(id);

  const used = new Map<number, number>();
  const nodes = all.map((id) => {
    const col = depth.get(id) ?? 0;
    const row = used.get(col) ?? 0;
    used.set(col, row + 1);
    return { id, label: id, initial: id === flow.initial, platform: id === TAKE_MESSAGE && !Object.hasOwn(flow.nodes, id), position: { x: col * COLUMN, y: row * ROW } };
  });
  return { nodes, edges };
}

const IDENTIFIER = /^[a-z][a-z0-9_]*$/;

export function stepIdProblem(flow: AgentFlow, current: string, next: string): string | null {
  if (RESERVED_STEPS.includes(next)) return `Step id ${next} is reserved.`;
  if (!IDENTIFIER.test(next) || next.length > 48) return "Use lowercase letters, numbers and underscores, starting with a letter (48 characters at most).";
  if (next !== current && Object.hasOwn(flow.nodes, next)) return `Step id ${next} is already used.`;
  return null;
}

export function toolWarnings(flow: AgentFlow, builtins: Record<string, unknown>): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const [id, step] of Object.entries(flow.nodes)) {
    const off = (step.tools ?? []).filter((t) => !builtins[t]).map((t) => `step ${id} uses ${t} but tools.builtins.${t} is off`);
    if (off.length) out[id] = off;
  }
  return out;
}

export function flowErrors(flow: AgentFlow): string[] {
  const errors: string[] = [];
  const ids = Object.keys(flow.nodes);
  if (ids.length === 0) errors.push("Add at least one step.");
  for (const id of ids) {
    const problem = stepIdProblem({ ...flow, nodes: {} }, id, id);
    if (problem) errors.push(problem.startsWith("Step id") ? problem : `Step id "${id}": ${problem}`);
  }
  if (ids.length > 0 && !Object.hasOwn(flow.nodes, flow.initial)) errors.push(`Initial step ${flow.initial || "(none)"} is not a step.`);
  for (const [id, step] of Object.entries(flow.nodes)) {
    const names = new Set<string>();
    for (const x of exitsOf(step)) {
      if (!IDENTIFIER.test(x.name) || x.name.length > 48) errors.push(`Exit name "${x.name}" of step ${id} must be lowercase letters, numbers and underscores, starting with a letter.`);
      if (names.has(x.name)) errors.push(`Step ${id} has two exits named ${x.name}.`);
      names.add(x.name);
      if (!known(flow, x.to)) errors.push(`Exit ${x.name} of step ${id} goes to unknown step ${x.to}.`);
    }
  }
  return errors;
}
