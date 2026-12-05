export type VariableRow = { id: string; name: string; kind: "string" | "number" | "boolean"; value: string };

const DECIMAL = /^-?(\d+(\.\d+)?|\.\d+)$/;

export function rowsToVariables(rows: VariableRow[]): { variables: Record<string, string | number | boolean>; errors: Record<string, string> } {
  const variables: Record<string, string | number | boolean> = {};
  const errors: Record<string, string> = {};
  for (const r of rows) {
    const name = r.name.trim();
    if (!name) errors[r.id] = "Name is required.";
    else if (name.startsWith("_")) errors[r.id] = "Names starting with _ are reserved.";
    else if (name in variables) errors[r.id] = "Duplicate name.";
    else if (r.kind === "number") {
      const raw = r.value.trim();
      if (!DECIMAL.test(raw)) errors[r.id] = "Enter a number.";
      else variables[name] = Number(raw);
    } else variables[name] = r.kind === "boolean" ? r.value === "true" : r.value;
  }
  return { variables, errors };
}
