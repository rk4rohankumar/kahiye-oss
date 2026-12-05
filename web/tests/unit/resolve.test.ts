import { describe, expect, it, vi } from "vitest";

const me = vi.hoisted(() => ({
  current: {
    user: { id: "u1", email: "pa@x.test", display_name: null, is_platform_admin: true },
    memberships: [{ tenant_id: "t1", slug: "acme", role: "viewer", status: "active" }],
  },
}));
const GET = vi.hoisted(() => vi.fn(async () => ({ data: [{ id: "t2", slug: "other", status: "frozen" }] })));

vi.mock("react", async (actual) => ({ ...(await actual<typeof import("react")>()), cache: <T>(fn: T) => fn }));
vi.mock("@/lib/api/server", () => ({ getMe: async () => me.current, serverApi: async () => ({ GET }) }));
vi.mock("next/navigation", () => ({
  notFound: () => {
    throw new Error("not found");
  },
}));

import { resolveTenant } from "@/lib/api/resolve";

describe("resolveTenant", () => {
  it("makes a platform admin an owner even where they hold a lesser membership", async () => {
    expect(await resolveTenant("acme")).toMatchObject({ tenantId: "t1", role: "owner", status: "active" });
    expect(await resolveTenant("other")).toMatchObject({ tenantId: "t2", role: "owner", status: "frozen" });
  });

  it("keeps a member's own role and hides other tenants", async () => {
    me.current = { ...me.current, user: { ...me.current.user, is_platform_admin: false } };
    expect(await resolveTenant("acme")).toMatchObject({ tenantId: "t1", role: "viewer" });
    await expect(resolveTenant("other")).rejects.toThrow("not found");
  });
});
