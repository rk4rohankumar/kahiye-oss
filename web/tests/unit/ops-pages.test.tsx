// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AuditPage from "@/app/(app)/[tenant]/audit/page";
import CallPage from "@/app/(app)/[tenant]/calls/[id]/page";
import CallsPage from "@/app/(app)/[tenant]/calls/page";
import { TenantProvider } from "@/components/shell/TenantContext";
import { isInvalidCursor, pageHref } from "@/lib/paging";

const GET = vi.fn();
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role: "owner", status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }), notFound: () => { throw new Error("not found"); } }));

const CALL = "0198a000-0000-7000-8000-0000000000c1";
const BAD_CURSOR = {
  code: "validation_failed",
  message: "the request is invalid",
  errors: [{ loc: ["query", "cursor"], msg: "the cursor is not valid", type: "invalid_cursor" }],
};
const fail = (status: number, error: unknown) => ({ data: undefined, error, response: new Response(null, { status }) });

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  GET.mockReset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const inTenant = (ui: React.ReactElement) => render(<TenantProvider value={{ tenantId: "t1", slug: "acme", role: "owner", status: "active" }}>{ui}</TenantProvider>);

describe("cursor links", () => {
  it("builds page links from set filters and the cursor", () => {
    expect(pageHref("/acme/calls", { direction: "inbound", status: undefined })).toBe("/acme/calls?direction=inbound");
    expect(pageHref("/acme/calls", {}, null)).toBe("/acme/calls");
    expect(pageHref("/acme/audit", { action: "number.register & co" }, "c/1+2")).toBe("/acme/audit?action=number.register+%26+co&cursor=c%2F1%2B2");
  });

  it("recognises an invalid_cursor 422 only", () => {
    expect(isInvalidCursor(new Response(null, { status: 422 }), BAD_CURSOR)).toBe(true);
    expect(isInvalidCursor(new Response(null, { status: 422 }), { code: "validation_failed", message: "x", errors: [{ loc: ["query", "limit"], msg: "x", type: "x" }] })).toBe(false);
    expect(isInvalidCursor(new Response(null, { status: 500 }), BAD_CURSOR)).toBe(false);
  });
});

describe("ops server pages", () => {
  it("call detail render fetches only the call, never sensitive data", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const delivery = { event_type: "call.ended", status: "failed", attempt: 1, last_status_code: 500 };
    GET.mockResolvedValue({
      data: {
        id: CALL, direction: "inbound", status: "ended", ended_reason: null, from_e164: "+919000000002", to_e164: "+919000000001",
        requested_at: "2026-10-22T10:00:00Z", answered_at: null, ended_at: null, billable_seconds: null, cost_inr: null, is_test: false,
        latency: null, recording_status: "uploaded", agent_version_id: null, persona_version_id: null, webhook_deliveries: [delivery, delivery],
      },
      response: new Response(null, { status: 200 }),
    });
    inTenant(await CallPage({ params: Promise.resolve({ tenant: "acme", id: CALL }) }));
    expect(GET).toHaveBeenCalledTimes(1);
    expect(GET.mock.calls[0]![0]).toBe("/v1/calls/{call_id}");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getAllByText("call.ended")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Show transcript and debug data" })).toBeTruthy();
    expect(errors.mock.calls.flat().join(" ")).not.toMatch(/same key/);
  });

  it("calls page offers Back to newest, keeping filters, for an invalid cursor", async () => {
    GET.mockResolvedValue(fail(422, BAD_CURSOR));
    render(await CallsPage({ params: Promise.resolve({ tenant: "acme" }), searchParams: Promise.resolve({ direction: "inbound", cursor: "junk" }) }));
    expect(screen.getByRole("alert").textContent).toMatch(/no longer valid/i);
    expect(screen.getByRole("link", { name: "Back to newest" }).getAttribute("href")).toBe("/acme/calls?direction=inbound");
  });

  it("calls page links Older with the next cursor", async () => {
    GET.mockResolvedValue({ data: { items: [], next_cursor: "n1" }, response: new Response(null, { status: 200 }) });
    render(await CallsPage({ params: Promise.resolve({ tenant: "acme" }), searchParams: Promise.resolve({ status: "ended" }) }));
    expect(screen.getByRole("link", { name: "Older" }).getAttribute("href")).toBe("/acme/calls?status=ended&cursor=n1");
    expect(screen.queryByRole("link", { name: "Back to newest" })).toBeNull();
  });

  it("audit page offers Back to newest for an invalid cursor", async () => {
    GET.mockResolvedValue(fail(422, BAD_CURSOR));
    render(await AuditPage({ params: Promise.resolve({ tenant: "acme" }), searchParams: Promise.resolve({ action: "number.register", cursor: "junk" }) }));
    expect(screen.getByRole("alert").textContent).toMatch(/no longer valid/i);
    expect(screen.getByRole("link", { name: "Back to newest" }).getAttribute("href")).toBe("/acme/audit?action=number.register");
  });
});
