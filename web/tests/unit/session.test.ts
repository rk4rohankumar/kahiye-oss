import { describe, expect, it } from "vitest";
import { isOpenPath, readCsrf } from "@/lib/session";

describe("session helpers", () => {
  it("reads the csrf cookie and survives a malformed escape", () => {
    expect(readCsrf("a=1; kahiye_csrf=tok%20x")).toBe("tok x");
    expect(readCsrf("kahiye_csrf=bad%zz")).toBe("bad%zz");
    expect(readCsrf("other=1")).toBeNull();
  });

  it("knows the open auth paths with a boundary", () => {
    for (const p of ["/login", "/reset", "/reset/t", "/invite/t"]) expect(isOpenPath(p), p).toBe(true);
    for (const p of ["/resets", "/loginx", "/agents"]) expect(isOpenPath(p), p).toBe(false);
  });
});
