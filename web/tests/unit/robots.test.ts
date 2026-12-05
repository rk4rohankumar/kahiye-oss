import { describe, expect, it } from "vitest";
import robots from "@/app/robots";

describe("robots.txt", () => {
  it("keeps token links out of crawlers but leaves app pages crawlable for Lighthouse SEO", () => {
    const rules = robots().rules;
    const rule = Array.isArray(rules) ? rules[0]! : rules;
    expect(rule.userAgent).toBe("*");
    expect(rule.disallow).toEqual(["/invite/", "/reset/", "/api/"]);
  });
});
