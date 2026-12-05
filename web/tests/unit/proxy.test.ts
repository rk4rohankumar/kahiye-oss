import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { proxy } from "@/proxy";

const request = (path: string, cookie?: string) =>
  new NextRequest(`http://localhost:3000${path}`, cookie ? { headers: { cookie } } : undefined);
const passes = (res: Response) => res.headers.get("x-middleware-next") === "1";

describe("proxy", () => {
  it("redirects a cookieless request to /login with next", () => {
    const res = proxy(request("/agents?tab=1"));
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get("location")!);
    expect(location.pathname).toBe("/login");
    expect(location.searchParams.get("next")).toBe("/agents?tab=1");
  });

  it("lets auth pages, assets and /api through", () => {
    for (const path of [
      "/login",
      "/invite/abc",
      "/reset",
      "/reset/token",
      "/_next/static/x.js",
      "/robots.txt",
      "/favicon.ico",
      "/icon.svg",
    ]) {
      expect(passes(proxy(request(path))), path).toBe(true);
    }
  });

  it("does not open paths that merely start with /reset", () => {
    expect(passes(proxy(request("/resets")))).toBe(false);
    expect(passes(proxy(request("/reset-all")))).toBe(false);
    expect(passes(proxy(request("/icon.svgx")))).toBe(false);
  });

  it("accepts either session cookie name", () => {
    expect(passes(proxy(request("/agents", "kahiye_session=a")))).toBe(true);
    expect(passes(proxy(request("/agents", "__Host-kahiye_session=a")))).toBe(true);
    expect(passes(proxy(request("/agents", "other=a")))).toBe(false);
  });

  describe("api forwarding", () => {
    afterEach(() => vi.unstubAllEnvs());
    const rewrite = (res: Response) => res.headers.get("x-middleware-rewrite");

    it("rewrites /api/v1 to the api url read at request time, without a session", () => {
      vi.stubEnv("KAHIYE_API_INTERNAL_URL", "http://api.internal:9001");
      expect(rewrite(proxy(request("/api/v1/me?x=1")))).toBe("http://api.internal:9001/api/v1/me?x=1");
      vi.stubEnv("KAHIYE_API_INTERNAL_URL", "http://other.internal:7/");
      expect(rewrite(proxy(request("/api/v1/auth/login")))).toBe("http://other.internal:7/api/v1/auth/login");
    });

    it("forwards nothing outside /api/v1", () => {
      for (const path of ["/api", "/api/v2/me", "/api/v1x", "/api/internal/metrics"]) {
        const res = proxy(request(path, "kahiye_session=a"));
        expect(res.status, path).toBe(404);
        expect(rewrite(res), path).toBeNull();
      }
    });
  });
});
