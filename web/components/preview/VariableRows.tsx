"use client";

import { useRef } from "react";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import type { VariableRow } from "@/lib/variables";

type Props = {
  idPrefix: string;
  rows: VariableRow[];
  errors: Record<string, string>;
  onChange: (rows: VariableRow[]) => void;
  /** Accessible noun for each row, e.g. "Variable" gives "Variable 1 name" and "Add variable". */
  label?: string;
};

export function VariableRows({ idPrefix, rows, errors, onChange, label = "Variable" }: Props) {
  const nextId = useRef(1);
  const noun = label.toLowerCase();
  const update = (id: string, patch: Partial<VariableRow>) => onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));

  return (
    <>
      {rows.map((r, i) => {
        const n = i + 1;
        return (
          <div key={r.id} className="flex flex-wrap items-start gap-3">
            <Field id={`${idPrefix}-name-${r.id}`} label={`${label} ${n} name`} value={r.name} error={errors[r.id]} onChange={(e) => update(r.id, { name: e.target.value })} />
            <Select
              id={`${idPrefix}-kind-${r.id}`}
              label={`${label} ${n} type`}
              value={r.kind}
              onChange={(e) => update(r.id, { kind: e.target.value as VariableRow["kind"], value: e.target.value === "boolean" ? "false" : "" })}
            >
              <option value="string">Text</option>
              <option value="number">Number</option>
              <option value="boolean">Yes/No</option>
            </Select>
            {r.kind === "boolean" ? (
              <Select id={`${idPrefix}-value-${r.id}`} label={`${label} ${n} value`} value={r.value} onChange={(e) => update(r.id, { value: e.target.value })}>
                <option value="true">true</option>
                <option value="false">false</option>
              </Select>
            ) : (
              <Field
                id={`${idPrefix}-value-${r.id}`}
                label={`${label} ${n} value`}
                value={r.value}
                inputMode={r.kind === "number" ? "decimal" : undefined}
                onChange={(e) => update(r.id, { value: e.target.value })}
              />
            )}
            <Button variant="secondary" className="mt-6" onClick={() => onChange(rows.filter((x) => x.id !== r.id))} aria-label={`Remove ${noun} ${n}`}>
              Remove
            </Button>
          </div>
        );
      })}
      <div>
        <Button variant="secondary" onClick={() => onChange([...rows, { id: String(nextId.current++), name: "", kind: "string", value: "" }])}>
          Add {noun}
        </Button>
      </div>
    </>
  );
}
