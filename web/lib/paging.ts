import type { ApiErrorBody } from "@/lib/api/errors";

export function pageHref(base: string, filters: Record<string, string | undefined>, cursor?: string | null): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value);
  if (cursor) query.set("cursor", cursor);
  const qs = query.toString();
  return qs ? `${base}?${qs}` : base;
}

export function isInvalidCursor(response: Response | undefined, error: unknown): boolean {
  if (response?.status !== 422) return false;
  return ((error as ApiErrorBody | undefined)?.errors ?? []).some((e) => e.type === "invalid_cursor");
}
