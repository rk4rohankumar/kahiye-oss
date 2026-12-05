export const SESSION_COOKIES = ["__Host-kahiye_session", "kahiye_session"] as const;
export const CSRF_COOKIES = ["__Host-kahiye_csrf", "kahiye_csrf"] as const;

export function readCsrf(cookieHeader: string): string | null {
  for (const part of cookieHeader.split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name && (CSRF_COOKIES as readonly string[]).includes(name)) {
      const raw = value.join("=");
      try {
        return decodeURIComponent(raw);
      } catch {
        return raw;
      }
    }
  }
  return null;
}

const AUTH_PAGES = [/^\/login$/, /^\/invite(\/|$)/, /^\/reset(\/|$)/];

export function isAuthPage(pathname: string): boolean {
  return AUTH_PAGES.some((re) => re.test(pathname));
}

const OPEN = [...AUTH_PAGES, /^\/_next(\/|$)/, /^\/robots\.txt$/, /^\/favicon\.ico$/, /^\/icon\.svg$/, /^\/api(\/|$)/, /^\/healthz$/];

export function isOpenPath(pathname: string): boolean {
  return OPEN.some((re) => re.test(pathname));
}
