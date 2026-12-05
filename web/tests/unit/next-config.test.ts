import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import config from "../../next.config";

describe("next config headers", () => {
  it("keeps tokens out of referrers and caches on invite and reset pages", async () => {
    const rules = await config.headers!();
    const rule = (source: string) => rules.find((r) => r.source === source)!;
    for (const source of ["/invite/:path*", "/reset/:path*"]) {
      const h = Object.fromEntries(rule(source).headers.map((x) => [x.key, x.value]));
      expect(h["Referrer-Policy"]).toBe("no-referrer");
      expect(h["Cache-Control"]).toBe("no-store");
    }
    const all = Object.fromEntries(rule("/:path*").headers.map((x) => [x.key, x.value]));
    expect(all["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
  });
});

describe("deploy readiness", () => {
  it("has no build-time api rewrite (the proxy forwards /api/v1 at runtime)", () => {
    expect(config.rewrites).toBeUndefined();
  });

  it("lets the /api proxy wait out a 40 s Test connection", () => {
    expect(config.experimental?.proxyTimeout).toBe(60_000);
  });

  it("lets an import body past the server's 10 MB + 64 KiB limit reach the api, so it answers 413", () => {
    expect(config.experimental?.proxyClientMaxBodySize).toBe("11mb");
    expect(11 * 1024 * 1024).toBeGreaterThan(10 * 1024 * 1024 + 64 * 1024);
  });

  it("keeps env files out of the docker build context", () => {
    const ignored = readFileSync(new URL("../../.dockerignore", import.meta.url), "utf8").split("\n").map((l) => l.trim());
    expect(ignored).toContain(".env*");
  });
});
