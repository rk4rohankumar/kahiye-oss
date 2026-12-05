import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";

export type FieldDef = {
  key: string;
  type: string;
  enum_values?: string[];
  description?: string;
  required?: boolean;
  collect_in_call?: boolean;
  trend?: boolean;
  memory_visible?: boolean;
  pii?: boolean;
};
export type OutcomeDef = { key: string; description?: string };

const TYPES = ["string", "number", "boolean", "enum", "date", "phone"];
const FLAGS = [
  ["required", "Required"],
  ["collect_in_call", "Collect in call"],
  ["trend", "Trend"],
  ["memory_visible", "Memory visible"],
  ["pii", "Contains personal data"],
] as const;

type Props = {
  fields: FieldDef[];
  outcomes: OutcomeDef[];
  disabled?: boolean;
  errors?: Record<string, string>;
  onFields: (next: FieldDef[]) => void;
  onOutcomes: (next: OutcomeDef[]) => void;
};

type Row = { id: number; enumText: string };
let counter = 0;
const mint = (enumText = ""): Row => ({ id: counter++, enumText });

export function FieldsEditor({ fields, outcomes, disabled, errors = {}, onFields, onOutcomes }: Props) {
  const [fieldRows, setFieldRows] = useState<Row[]>(() => fields.map((f) => mint((f.enum_values ?? []).join(", "))));
  const [outcomeIds, setOutcomeIds] = useState<number[]>(() => outcomes.map(() => counter++));
  const setEnumText = (i: number, text: string) => setFieldRows((rows) => rows.map((r, j) => (j === i ? { ...r, enumText: text } : r)));
  const patchField = (i: number, patch: Partial<FieldDef>) => onFields(fields.map((f, j) => (j === i ? { ...f, ...patch } : f)));
  const patchOutcome = (i: number, patch: Partial<OutcomeDef>) => onOutcomes(outcomes.map((o, j) => (j === i ? { ...o, ...patch } : o)));
  return (
    <div className="flex flex-col gap-4">
      {fields.map((f, i) => (
        <fieldset key={fieldRows[i]?.id ?? `f${i}`} disabled={disabled} className="flex flex-col gap-3 rounded-md border border-line p-4">
          <legend className="px-1 text-sm font-medium">Field {i + 1}</legend>
          <Field id={`field-${i}-key`} label={`Field ${i + 1} key`} error={errors[`fields.${i}.key`]} value={f.key} onChange={(e) => patchField(i, { key: e.target.value })} />
          <Select
            id={`field-${i}-type`}
            label={`Field ${i + 1} type`}
            value={f.type}
            onChange={(e) => {
              if (e.target.value !== "enum") setEnumText(i, "");
              patchField(i, { type: e.target.value, enum_values: e.target.value === "enum" ? (f.enum_values ?? []) : [] });
            }}
          >
            {TYPES.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </Select>
          {f.type === "enum" && (
            <Field
              id={`field-${i}-enum`}
              label={`Field ${i + 1} allowed values`}
              hint="Separated by commas."
              error={errors[`fields.${i}.enum_values`]}
              value={fieldRows[i]?.enumText ?? ""}
              onChange={(e) => {
                setEnumText(i, e.target.value);
                patchField(i, { enum_values: e.target.value.split(",").map((v) => v.trim()).filter(Boolean) });
              }}
            />
          )}
          <Field id={`field-${i}-description`} label={`Field ${i + 1} description`} value={f.description ?? ""} onChange={(e) => patchField(i, { description: e.target.value })} />
          <div className="flex flex-wrap gap-x-4">
            {FLAGS.map(([flag, label]) => (
              <label key={flag} className="flex min-h-10 items-center gap-2 text-sm">
                <input type="checkbox" checked={Boolean(f[flag])} onChange={(e) => patchField(i, { [flag]: e.target.checked })} />
                {label}
                <span className="sr-only"> for field {i + 1}</span>
              </label>
            ))}
          </div>
          <div>
            <Button variant="secondary" onClick={() => {
                setFieldRows((rows) => rows.filter((_, j) => j !== i));
                onFields(fields.filter((_, j) => j !== i));
              }}>
              Remove field {i + 1}
            </Button>
          </div>
        </fieldset>
      ))}
      <div>
        <Button variant="secondary" disabled={disabled} onClick={() => {
            setFieldRows((rows) => [...rows, mint()]);
            onFields([...fields, { key: "", type: "string" }]);
          }}>
          Add field
        </Button>
      </div>
      {outcomes.map((o, i) => (
        <fieldset key={outcomeIds[i] ?? `o${i}`} disabled={disabled} className="flex flex-col gap-3 rounded-md border border-line p-4">
          <legend className="px-1 text-sm font-medium">Outcome {i + 1}</legend>
          <Field id={`outcome-${i}-key`} label={`Outcome ${i + 1} key`} error={errors[`outcomes.${i}.key`]} value={o.key} onChange={(e) => patchOutcome(i, { key: e.target.value })} />
          <Field id={`outcome-${i}-description`} label={`Outcome ${i + 1} description`} value={o.description ?? ""} onChange={(e) => patchOutcome(i, { description: e.target.value })} />
          <div>
            <Button variant="secondary" onClick={() => {
                setOutcomeIds((ids) => ids.filter((_, j) => j !== i));
                onOutcomes(outcomes.filter((_, j) => j !== i));
              }}>
              Remove outcome {i + 1}
            </Button>
          </div>
        </fieldset>
      ))}
      <div>
        <Button variant="secondary" disabled={disabled} onClick={() => {
            setOutcomeIds((ids) => [...ids, counter++]);
            onOutcomes([...outcomes, { key: "" }]);
          }}>
          Add outcome
        </Button>
      </div>
    </div>
  );
}
