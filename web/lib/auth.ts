import { formErrors, messageOf, type ApiErrorBody } from "@/lib/api/errors";

export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.includes("\\")) return "/";
  if (/[\u0000-\u001f]/.test(next)) return "/";
  return next;
}

export function retryMessage(response: Response): string {
  const seconds = Number.parseInt(response.headers.get("Retry-After") ?? "", 10);
  const minutes = Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds / 60) : 1;
  return `Too many attempts. Try again in ${minutes} ${minutes === 1 ? "minute" : "minutes"}.`;
}

export type Failure = { form?: string; code?: string; fields: Record<string, string> };

export function failureOf(response: Response, error: unknown, fieldMap: Record<string, string> = {}): Failure {
  if (response.status === 429) return { form: retryMessage(response), fields: {} };
  const body = error as ApiErrorBody | undefined;
  const raw = body && typeof body === "object" ? formErrors(body) : {};
  const fields: Record<string, string> = {};
  for (const [key, msg] of Object.entries(raw)) fields[fieldMap[key] ?? key] = msg;
  if (Object.keys(fields).length > 0) return { fields };
  return { form: messageOf(error), code: body && typeof body === "object" ? body.code : undefined, fields: {} };
}
