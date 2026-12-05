import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");
const token = (name: string): string => {
  const match = css.match(new RegExp(`--color-${name}:\\s*(#[0-9a-fA-F]{6})`));
  if (!match) throw new Error(`token ${name} missing`);
  return match[1]!;
};

const channel = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const luminance = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => channel(parseInt(hex.slice(i, i + 2), 16) / 255)) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
};

const TEXT_PAIRS: [string, string][] = [
  ["ink", "surface"],
  ["ink", "canvas"],
  ["muted", "surface"],
  ["muted", "canvas"],
  ["accent", "surface"],
  ["accent", "canvas"],
  ["accent-ink", "accent"],
  ["danger", "surface"],
  ["danger", "canvas"],
  ["ok", "surface"],
  ["ok", "canvas"],
  ["warn", "surface"],
  ["warn", "canvas"],
];
const UI_PAIRS: [string, string][] = [
  ["edge", "surface"],
  ["edge", "canvas"],
  ["accent", "surface"],
];

describe("design tokens", () => {
  it("every declared text/background pair is at least 4.5:1", () => {
    for (const [fg, bg] of TEXT_PAIRS) {
      expect(contrast(token(fg), token(bg)), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("every control boundary pair is at least 3:1", () => {
    for (const [fg, bg] of UI_PAIRS) {
      expect(contrast(token(fg), token(bg)), `${fg} on ${bg}`).toBeGreaterThanOrEqual(3);
    }
  });
});
