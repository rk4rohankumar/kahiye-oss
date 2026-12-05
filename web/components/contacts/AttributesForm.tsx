"use client";

import { useRef, useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";
import { ATTRIBUTE_TYPES, splitValues, type AttributeDef, type AttributeType } from "@/lib/contacts";
import { can } from "@/lib/tenant";

type Row = {
  id: number;
  key: string;
  label: string;
  type: AttributeType;
  enumText: string;
  prompt_visible: boolean;
  sensitive: boolean;
  pii: boolean;
};
type Flag = "prompt_visible" | "sensitive" | "pii";

const FLAGS: { flag: Flag; label: string }[] = [
  { flag: "prompt_visible", label: "Show to the agent" },
  { flag: "sensitive", label: "Sensitive" },
  { flag: "pii", label: "Personal data" },
];
const MAX_ATTRIBUTES = 100;

function toRow(def: AttributeDef, id: number): Row {
  return {
    id,
    key: def.key,
    label: def.label,
    type: def.type,
    enumText: (def.enum_values ?? []).join(", "),
    prompt_visible: def.prompt_visible,
    sensitive: def.sensitive,
    pii: def.pii,
  };
}

function toDef(row: Row): AttributeDef {
  return {
    key: row.key.trim(),
    label: row.label.trim(),
    type: row.type,
    enum_values: row.type === "enum" ? splitValues(row.enumText) : null,
    prompt_visible: row.prompt_visible,
    sensitive: row.sensitive,
    pii: row.pii,
  };
}

export function AttributesForm({ initial }: { initial: AttributeDef[] }) {
  const { tenantId, role, status } = useTenant();
  const writable = can(role, "config:write") && status !== "frozen";
  const nextId = useRef(initial.length);
  const [rows, setRows] = useState(() => initial.map(toRow));
  const [saved, setSaved] = useState(false);
  // Field errors are indexed by position in the body that was sent; mapping them through the sent row ids keeps
  // them on their own row after rows are added or removed.
  const [sentIds, setSentIds] = useState<number[]>([]);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async () => {
    setSaved(false);
    setSentIds(rows.map((r) => r.id));
    const { data, response, error } = await browserApi(tenantId).PUT("/v1/contact-attributes", { body: rows.map(toDef) });
    if (!response.ok || !data) return failureOf(response, error);
    nextId.current = data.length;
    setRows(data.map(toRow));
    setSaved(true);
    return null;
  });
  const byIndex = failure?.fields ?? {};
  const err = (row: Row, part?: string) => {
    const sent = sentIds.indexOf(row.id);
    return sent < 0 ? undefined : byIndex[part ? `${sent}.${part}` : `${sent}`];
  };

  const change = (id: number, patch: Partial<Row>) => {
    setSaved(false);
    setRows((all) => all.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  };
  const add = () => {
    setSaved(false);
    const id = nextId.current++;
    setRows((all) => [...all, { id, key: "", label: "", type: "string", enumText: "", prompt_visible: false, sensitive: false, pii: false }]);
  };
  const remove = (id: number) => {
    setSaved(false);
    setRows((all) => all.filter((r) => r.id !== id));
  };

  return (
    <form ref={form} onSubmit={onSubmit} className="flex flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form} />
      {rows.length === 0 && <p className="text-sm text-muted">No attributes declared yet.</p>}
      {rows.map((row, i) => (
        <fieldset key={row.id} className="flex flex-col gap-3 rounded-md border border-line bg-surface p-4">
          <legend className="sr-only">Attribute {i + 1}</legend>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field
              id={`attr-${row.id}-key`}
              label="Key"
              value={row.key}
              onChange={(e) => change(row.id, { key: e.target.value })}
              disabled={!writable}
              required
              maxLength={48}
              pattern="[a-z][a-z0-9_]*"
              hint="Starts with a letter; lowercase letters, digits and _"
              error={err(row, "key")}
            />
            <Field
              id={`attr-${row.id}-label`}
              label="Label"
              value={row.label}
              onChange={(e) => change(row.id, { label: e.target.value })}
              disabled={!writable}
              required
              maxLength={80}
              error={err(row, "label")}
            />
            <Select
              id={`attr-${row.id}-type`}
              label="Type"
              value={row.type}
              onChange={(e) => change(row.id, { type: e.target.value as AttributeType })}
              disabled={!writable}
              error={err(row, "type")}
            >
              {ATTRIBUTE_TYPES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </Select>
          </div>
          {row.type === "enum" && (
            <Field
              id={`attr-${row.id}-values`}
              label="Enum values"
              hint="Separate values with commas"
              value={row.enumText}
              onChange={(e) => change(row.id, { enumText: e.target.value })}
              disabled={!writable}
              required
              error={err(row, "enum_values")}
            />
          )}
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            {FLAGS.map(({ flag, label }) => (
              <label key={flag} className="flex min-h-10 items-center gap-2 text-sm">
                <input type="checkbox" checked={row[flag]} onChange={(e) => change(row.id, { [flag]: e.target.checked })} disabled={!writable} />
                {label}
              </label>
            ))}
            {writable && (
              <Button variant="secondary" className="ml-auto" aria-label={`Remove ${row.key || `attribute ${i + 1}`}`} onClick={() => remove(row.id)}>
                Remove
              </Button>
            )}
          </div>
          {err(row) && <p className="text-sm text-danger">{err(row)}</p>}
        </fieldset>
      ))}
      {writable && (
        <div className="flex flex-wrap gap-3">
          <Button variant="secondary" onClick={add} disabled={rows.length >= MAX_ATTRIBUTES}>
            Add attribute
          </Button>
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : "Save attributes"}
          </Button>
        </div>
      )}
      <p role="status" className="text-sm text-ok">
        {saved ? "Attributes saved." : ""}
      </p>
    </form>
  );
}
