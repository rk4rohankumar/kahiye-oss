export type DiffEntry = { path: string; kind: "added" | "removed" | "changed"; before?: unknown; after?: unknown };

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const entriesOf = (v: unknown): [string, unknown][] | null =>
  Array.isArray(v) ? v.map((x, i) => [String(i), x]) : isObject(v) ? Object.entries(v) : null;

function walk(before: unknown, after: unknown, path: string, out: DiffEntry[]) {
  const b = entriesOf(before);
  const a = entriesOf(after);
  if (b && a && Array.isArray(before) === Array.isArray(after)) {
    const beforeMap = new Map(b);
    const afterMap = new Map(a);
    for (const key of new Set([...beforeMap.keys(), ...afterMap.keys()])) {
      const child = path ? `${path}.${key}` : key;
      if (!afterMap.has(key)) out.push({ path: child, kind: "removed", before: beforeMap.get(key) });
      else if (!beforeMap.has(key)) out.push({ path: child, kind: "added", after: afterMap.get(key) });
      else walk(beforeMap.get(key), afterMap.get(key), child, out);
    }
    return;
  }
  if (JSON.stringify(before) !== JSON.stringify(after)) out.push({ path, kind: "changed", before, after });
}

export function diffConfigs(before: unknown, after: unknown): DiffEntry[] {
  const out: DiffEntry[] = [];
  walk(before, after, "", out);
  return out.sort((x, y) => (x.path < y.path ? -1 : x.path > y.path ? 1 : 0));
}
