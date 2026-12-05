// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VersionList } from "@/components/agents/VersionList";
import { TenantProvider } from "@/components/shell/TenantContext";
import TenantError from "@/app/(app)/[tenant]/error";
import PersonasPage from "@/app/(app)/[tenant]/personas/page";

const GET = vi.fn();
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role: "owner", status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }) }));

afterEach(() => {
  cleanup();
  GET.mockReset();
  vi.unstubAllGlobals();
});

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });

describe("persona pages", () => {
  it("renders an alert, not the empty state, when the list fails to load", async () => {
    GET.mockResolvedValue({ data: undefined, response: new Response(null, { status: 500 }) });
    render(await PersonasPage({ params: Promise.resolve({ tenant: "acme" }) }));
    expect(screen.getByRole("alert").textContent).toContain("Could not load personas");
    expect(screen.queryByText("No personas yet.")).toBeNull();
  });

  it("error boundary offers a retry", async () => {
    const reset = vi.fn();
    render(<TenantError error={new Error("x")} reset={reset} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
    expect(reset).toHaveBeenCalled();
  });

  it("version list separates network, rate-limit and rollback rejection messages", async () => {
    const user = userEvent.setup();
    const ID = "0198a000-0000-7000-8000-0000000000aa";
    const V1 = "0198a000-0000-7000-8000-0000000000b1";
    const V2 = "0198a000-0000-7000-8000-0000000000b2";
    const versions = [
      { id: V1, version_no: 1, config_hash: "a", published_at: "2026-01-01T00:00:00Z", published_by_email: "a@example.test" },
      { id: V2, version_no: 2, config_hash: "b", published_at: "2026-01-02T00:00:00Z", published_by_email: "a@example.test" },
    ];
    const fetchMock = vi.fn().mockResolvedValueOnce(json(200, versions));
    vi.stubGlobal("fetch", fetchMock);
    Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/personas" }, configurable: true });
    render(
      <TenantProvider value={{ tenantId: "t1", slug: "acme", role: "owner", status: "active" }}>
        <VersionList kind="persona" id={ID} currentVersionId={V2} />
      </TenantProvider>,
    );
    await screen.findByText("Version 1");
    fetchMock.mockRejectedValueOnce(new TypeError("down"));
    await user.click(screen.getAllByRole("button", { name: /^View/ })[0]!);
    expect((await screen.findByRole("alert")).textContent).toBe("Could not reach the server. Try again.");
    fetchMock.mockResolvedValueOnce(json(429, { code: "rate_limited", message: "x" }, { "Retry-After": "60" }));
    await user.click(screen.getAllByRole("button", { name: /^View/ })[0]!);
    expect((await screen.findByRole("alert")).textContent).toContain("Try again in 1 minute");
    await user.click(screen.getByRole("button", { name: /^Roll back/ }));
    fetchMock.mockResolvedValueOnce(
      json(422, { code: "publish_rejected", message: "no", errors: [{ loc: ["config", "tone"], msg: "bad tone", type: "x" }] }),
    );
    await user.click(screen.getByRole("button", { name: /Confirm roll back/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("tone: bad tone");
  });
});
