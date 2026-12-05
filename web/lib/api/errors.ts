export type ApiErrorBody = {
  code: string;
  message: string;
  errors?: { loc: (string | number)[]; msg: string; type: string }[];
};

const FALLBACK = "something went wrong";
const WRAPPERS = new Set(["body", "config"]);

function isApiErrorBody(body: unknown): body is ApiErrorBody {
  return typeof body === "object" && body !== null && typeof (body as ApiErrorBody).message === "string";
}

export function formErrors(body: ApiErrorBody): Record<string, string> {
  const out: Record<string, string> = {};
  for (const { loc, msg } of body.errors ?? []) {
    let start = 0;
    while (start < loc.length && WRAPPERS.has(String(loc[start]))) start += 1;
    const path = loc.slice(start).join(".");
    if (path && !(path in out)) out[path] = msg;
  }
  return out;
}

export function messageOf(body: unknown): string {
  return isApiErrorBody(body) ? body.message : FALLBACK;
}
