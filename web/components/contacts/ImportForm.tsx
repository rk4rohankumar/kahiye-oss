"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import { failureOf } from "@/lib/auth";
import { IMPORT_TOO_LARGE, MAX_IMPORT_BYTES, templateHref, type ImportReport } from "@/lib/contacts";

const COUNTS: { key: keyof ImportReport; label: string }[] = [
  { key: "inserted", label: "Inserted" },
  { key: "updated", label: "Updated" },
  { key: "adopted", label: "Adopted" },
  { key: "merged", label: "Merged" },
  { key: "rejected", label: "Rejected" },
];

/** `attributeKeys` null: the attributes could not be loaded, so no template is offered rather than a wrong one. */
export function ImportForm({ attributeKeys }: { attributeKeys: string[] | null }) {
  const { tenantId } = useTenant();
  const router = useRouter();
  const [report, setReport] = useState<ImportReport | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async () => {
    const file = input.current?.files?.[0];
    if (!file || file.size === 0) return { form: "Choose a CSV file to import.", fields: {} };
    if (file.size > MAX_IMPORT_BYTES) return { form: IMPORT_TOO_LARGE, fields: {} };
    setReport(null);
    const { data: result, response, error } = await browserApi(tenantId).POST("/v1/contacts/import", {
      body: { file: "" },
      bodySerializer: () => {
        const body = new FormData();
        body.append("file", file, file.name);
        return body;
      },
    });
    if (!response.ok || !result) return failureOf(response, error);
    setReport(result);
    router.refresh();
    return null;
  });

  return (
    <div className="flex flex-col gap-4">
      <form ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
        <FormError innerRef={alert} message={failure?.form} />
        <Field
          ref={input}
          id="contacts-file"
          name="file"
          type="file"
          accept=".csv,text/csv"
          label="CSV file"
          hint="A header row with a phone column. Up to 10 MB and 50,000 rows."
        />
        <div className="flex flex-wrap items-center gap-4">
          <Button type="submit" disabled={pending}>
            {pending ? "Importing…" : "Import"}
          </Button>
          {attributeKeys && (
            <a href={templateHref(attributeKeys)} download="contacts-template.csv" className="text-sm text-accent underline">
              Download template
            </a>
          )}
        </div>
      </form>
      {report && (
        <section aria-labelledby="import-result-heading" className="flex flex-col gap-3">
          <h3 id="import-result-heading" className="text-base font-semibold">
            Import finished
          </h3>
          {report.ignored_columns.length > 0 && (
            <p className="text-sm">Ignored columns (not declared as attributes): {report.ignored_columns.join(", ")}</p>
          )}
          <dl className="flex flex-wrap gap-6 text-sm">
            {COUNTS.map(({ key, label }) => (
              <div key={key}>
                <dt className="text-muted">{label}</dt>
                <dd className="text-lg font-semibold">{String(report[key])}</dd>
              </div>
            ))}
          </dl>
          {report.issues.length > 0 && (
            <div className="overflow-x-auto rounded-md border border-line bg-surface">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Rows with problems</caption>
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="p-3 font-medium">Row</th>
                    <th scope="col" className="p-3 font-medium">Field</th>
                    <th scope="col" className="p-3 font-medium">Problem</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {report.issues.map((issue, i) => (
                    <tr key={`${issue.row}-${issue.code}-${i}`}>
                      <td className="p-3">{issue.row}</td>
                      <td className="p-3 font-mono">{issue.field ?? "—"}</td>
                      <td className="p-3">{issue.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
