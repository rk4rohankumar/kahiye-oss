import { existsSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("app icon", () => {
  it("ships an icon so browsers do not request a missing /favicon.ico", () => {
    expect(existsSync(new URL("../../app/icon.svg", import.meta.url))).toBe(true);
  });
});
