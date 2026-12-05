// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TenantProvider } from "@/components/shell/TenantContext";
import { Simulator } from "@/components/routing/Simulator";

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const NUMBER = { id: "0198a000-0000-7000-8000-0000000000aa", e164: "+919000000001", alias: "Desk" };
const AGENTS = [{ name: "Sales", versionId: "av-sales" }];
const PERSONAS = [{ name: "Riya", versionId: "pv-riya" }];
const RULE_NAMES = { r1: "Premium inbound", r2: "Frequent" };

const RESPONSE = {
  warnings: ["lookup_skipped_in_preview"],
  config_hash: "h",
  compiled: {},
  routing_trace: {
    ruleset_version: 3,
    inputs_digest: "d",
    inputs_preview: {},
    lookup: { outcome: "not_configured", dropped_attributes: [] },
    rules: [
      { rule_id: "r1", matched: false, first_failed_leaf: 'callee.attributes.segment eq "premium"' },
      { rule_id: "r2", matched: true, first_failed_leaf: null },
    ],
    chosen: { source: "rule", rank: 3, agent_version_id: "av-sales", persona_version_id: "pv-riya", language: "hi-IN" },
    candidates: [],
    warnings: ["lookup_skipped_in_preview"],
  },
};

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/routing" }, configurable: true });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const simulator = (numbers: (typeof NUMBER)[] | null = [NUMBER]) =>
  render(
    <TenantProvider value={{ tenantId: TENANT, slug: "acme", role: "editor", status: "active" }}>
      <Simulator numbers={numbers} agents={AGENTS} personas={PERSONAS} ruleNames={RULE_NAMES} />
    </TenantProvider>,
  );
const sent = async () => (await (fetchMock.mock.calls[0]![0] as Request).clone().json()) as Record<string, unknown>;

describe("routing simulator", () => {
  it("sends live_lookup and at from the simulator", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    simulator();
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "outbound");
    await userEvent.type(screen.getByLabelText("Callee phone"), "+919000000002");
    await userEvent.type(screen.getByLabelText("Date and time"), "2026-10-25T21:30");
    await userEvent.click(screen.getByLabelText("Ask the lookup API"));
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByText("Sales");
    expect((fetchMock.mock.calls[0]![0] as Request).url).toMatch(/\/api\/v1\/preview\/call$/);
    const body = await sent();
    expect(body).toMatchObject({
      direction: "outbound",
      phone_number_id: NUMBER.id,
      to_e164: "+919000000002",
      live_lookup: true,
      at: new Date("2026-10-25T21:30").toISOString(),
      draft: false,
    });
    expect(body).not.toHaveProperty("from_e164");
    expect(body).not.toHaveProperty("agent");
  });

  it("renders the rule trace with the first failed condition", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    simulator();
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    const table = await screen.findByRole("table", { name: "Rule trace" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByText("Premium inbound")).toBeTruthy();
    expect(within(rows[0]!).getByText("No")).toBeTruthy();
    expect(within(rows[0]!).getByText('callee.attributes.segment eq "premium"')).toBeTruthy();
    expect(within(rows[1]!).getByText("Frequent")).toBeTruthy();
    expect(within(rows[1]!).getByText("Yes")).toBeTruthy();
    const result = table.closest("[aria-live]")!;
    expect(result.getAttribute("aria-live")).toBe("polite");
    expect(within(result as HTMLElement).getByText("Riya")).toBeTruthy();
    expect(within(result as HTMLElement).getByText("hi-IN")).toBeTruthy();
    expect(within(result as HTMLElement).getByText(/A rule \(rank 3\)/)).toBeTruthy();
    expect(within(result as HTMLElement).getByText("Not configured")).toBeTruthy();
    expect(within(result as HTMLElement).getAllByText(/lookup_skipped_in_preview/)).toHaveLength(1);
  });

  it("sends the caller's phone on an inbound run", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    simulator();
    await userEvent.type(screen.getByLabelText("Caller phone"), "+919000000003");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByRole("table", { name: "Rule trace" });
    const body = await sent();
    expect(body).toMatchObject({ direction: "inbound", from_e164: "+919000000003", live_lookup: false });
    expect(body).not.toHaveProperty("to_e164");
    expect(body).not.toHaveProperty("at");
  });

  it("shows the api's 422 message", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "validation_failed", message: "the request is invalid", errors: [{ loc: ["body", "to_e164"], msg: "bad phone", type: "x" }] }));
    simulator();
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "outbound");
    await userEvent.type(screen.getByLabelText("Callee phone"), "+91");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByText(/bad phone/)).toBeTruthy();
  });

  it("asks for the callee's phone before an outbound run", async () => {
    simulator();
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "outbound");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(screen.getByText("Enter the callee's phone.")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows a network failure and lets Run be pressed again", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    simulator();
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Run" }).hasAttribute("disabled")).toBe(false);
  });

  it("explains when numbers could not be loaded", () => {
    simulator(null);
    expect(screen.getByText(/Could not load numbers/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Run" }).hasAttribute("disabled")).toBe(true);
  });
});
