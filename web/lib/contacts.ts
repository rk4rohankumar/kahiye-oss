import type { ApiErrorBody } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

export type Contact = components["schemas"]["ContactView"];
export type AttributeDef = components["schemas"]["ContactAttributeDef"];
export type AttributeType = AttributeDef["type"];
export type ImportReport = components["schemas"]["ImportReport"];

export const CSV_FIELDS = ["phone", "external_id", "name", "language", "timezone"] as const;
export const ATTRIBUTE_TYPES: AttributeType[] = ["string", "number", "boolean", "enum", "date"];

/** The Gate 0 refusal's message, or null when the response is anything else. */
export function gateMessage(response: Response | undefined, error: unknown): string | null {
  const body = error as ApiErrorBody | undefined;
  return response?.status === 403 && body?.code === "personal_data_disabled" ? body.message : null;
}

export function templateHref(attributeKeys: string[]): string {
  const header = [...CSV_FIELDS, ...attributeKeys].join(",");
  return `data:text/csv;charset=utf-8,${encodeURIComponent(`${header}\r\n`)}`;
}

export function splitValues(text: string): string[] {
  return text
    .split(",")
    .map((v) => v.trim())
    .filter(Boolean);
}

/** The server's CSV import limit (csv_import.MAX_BYTES); larger files are refused before uploading. */
export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;
export const IMPORT_TOO_LARGE = "The file is larger than 10 MB.";
