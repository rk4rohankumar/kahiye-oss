// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PreviewPanel } from "@/components/preview/PreviewPanel";
import { TenantProvider } from "@/components/shell/TenantContext";

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const TENANT = "0198a000-0000-7000-8000-000000000001";

const RESPONSE = {
  warnings: ["Voice for hi-IN has no audio yet"],
  config_hash: "abc123",
  routing_trace: {
    chosen: { language: "en-IN", rank: 0, source: "tenant_default" },
    inputs_digest: "d",
    inputs_preview: {},
    rules: [
      { rule_id: "vip", matched: false, first_failed_leaf: "callee.tier" },
      { rule_id: "default", matched: true },
    ],
    warnings: [],
  },
  compiled: {
    fixed_texts: { greeting: { "en-IN": { text: "Hello there" }, "hi-IN": { text: "Namaste" } } },
    flow: {
      initial_node: "main",
      role_message: "You are Riya, a helpful agent.",
      nodes: { main: { functions: [{ name: "transfer_to_human", description: "x", properties: {}, required: [] }], task_messages: [{ role: "user", content: "Greet the caller" }] } },
    },
  },
};

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/agents/x/preview" }, configurable: true });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const NUMBER = { id: "0198a000-0000-7000-8000-0000000000aa", e164: "+919000000001", alias: "Desk" };
const inTenant = (role: "owner" | "viewer" = "owner", numbers: (typeof NUMBER)[] | null = [NUMBER]) =>
  render(
    <TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status: "active" }}>
      <PreviewPanel agentSlug="support" numbers={numbers} />
    </TenantProvider>,
  );
const sent = async () => (await (fetchMock.mock.calls[0]![0] as Request).clone().json()) as Record<string, unknown>;

describe("preview panel", () => {
  it("sends draft true by default and renders the role message", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    const role = await screen.findByText("You are Riya, a helpful agent.");
    expect(role.tagName).toBe("PRE");
    const body = await sent();
    expect(body).toMatchObject({ direction: "inbound", agent: "support", draft: true, variables: {} });
    expect(body).not.toHaveProperty("callee");
    expect(screen.getByText("abc123")).toBeTruthy();
    expect(screen.getByText("Greet the caller")).toBeTruthy();
    expect(screen.getByText("transfer_to_human")).toBeTruthy();
    expect(screen.getByText("Namaste")).toBeTruthy();
    const table = screen.getByRole("table", { name: "Routing rules" });
    expect(within(table).getByText("callee.tier")).toBeTruthy();
    expect(screen.getByText(/no call is placed/i)).toBeTruthy();
  });

  it("shows warnings above the plan", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    const warning = await screen.findByText("Voice for hi-IN has no audio yet");
    const role = screen.getByText("You are Riya, a helpful agent.");
    expect(warning.compareDocumentPosition(role) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("reports invalid callee JSON without calling the api", async () => {
    inTenant();
    await userEvent.type(screen.getByLabelText("Callee fixture (JSON)"), "{{not json");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(screen.getByText(/callee fixture is not valid json/i)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("sends typed variables and a parsed callee", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 1 name"), "n");
    await userEvent.selectOptions(screen.getByLabelText("Variable 1 type"), "number");
    await userEvent.type(screen.getByLabelText("Variable 1 value"), "42");
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 2 name"), "b");
    await userEvent.selectOptions(screen.getByLabelText("Variable 2 type"), "boolean");
    await userEvent.selectOptions(screen.getByLabelText("Variable 2 value"), "true");
    await userEvent.click(screen.getByLabelText("Callee fixture (JSON)"));
    await userEvent.paste('{"first_name":"Asha"}');
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "outbound");
    await userEvent.type(screen.getByLabelText("Callee number"), "+919000000002");
    await userEvent.click(screen.getByLabelText("Use the unpublished draft"));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect(await sent()).toMatchObject({ direction: "outbound", draft: false, variables: { n: 42, b: true }, callee: { first_name: "Asha" } });
  });

  it("shows 422 problems by loc, other errors, and network failure", async () => {
    inTenant();
    fetchMock.mockResolvedValueOnce(json(422, { code: "validation_failed", message: "bad", errors: [{ loc: ["body", "variables", "n"], msg: "bad value", type: "x" }] }));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText("variables.n")).toBeTruthy();
    expect(screen.getByText(/bad value/)).toBeTruthy();
    fetchMock.mockResolvedValueOnce(json(500, { code: "internal", message: "boom" }));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText("boom")).toBeTruthy();
    expect(screen.queryByText("variables.n")).toBeNull();
    fetchMock.mockRejectedValueOnce(new TypeError("fail"));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Run preview" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("is unavailable to viewers", () => {
    inTenant("viewer");
    expect(screen.queryByRole("button", { name: "Run preview" })).toBeNull();
    expect(screen.getByText(/need editor access/i)).toBeTruthy();
  });

  it("sends the chosen number as the called number for inbound", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.type(screen.getByLabelText("Caller number"), "+919000000003");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect(await sent()).toMatchObject({ phone_number_id: NUMBER.id, to_e164: NUMBER.e164, from_e164: "+919000000003" });
  });

  it("sends the chosen number as the caller ID for outbound and requires the callee number", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "outbound");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(screen.getByText("Enter the callee's number.")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Callee number"), "+919000000002");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect(await sent()).toMatchObject({ direction: "outbound", phone_number_id: NUMBER.id, from_e164: NUMBER.e164, to_e164: "+919000000002" });
  });

  it("asks for a registered number before previewing", () => {
    inTenant("owner", []);
    expect(screen.getByText("Register a number before previewing a call.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Run preview" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("reports numbers that could not be loaded", () => {
    inTenant("owner", null);
    expect(screen.getByText("Could not load numbers. Reload to try again.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Run preview" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows warnings as a warning, not an error", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    const box = (await screen.findByText("Voice for hi-IN has no audio yet")).closest("[role]")!;
    expect(box.getAttribute("role")).toBe("status");
    expect(box.className).toMatch(/border-warn/);
    expect(box.className).not.toMatch(/danger/);
  });

  it("marks the result stale after any input edit, until it runs again", async () => {
    fetchMock.mockImplementation(async () => json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect(screen.queryByText(/inputs changed/i)).toBeNull();
    await userEvent.type(screen.getByLabelText("Caller number"), "+9");
    expect(screen.getByText(/inputs changed/i)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(screen.queryByText(/inputs changed/i)).toBeNull());
    expect(screen.getByText("abc123")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    expect(screen.getByText(/inputs changed/i)).toBeTruthy();
  });

  it("accepts only plain decimal numbers", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 1 name"), "n");
    await userEvent.selectOptions(screen.getByLabelText("Variable 1 type"), "number");
    for (const bad of ["0x10", "1e3", "1.", "Infinity", "1,5", "--1"]) {
      await userEvent.clear(screen.getByLabelText("Variable 1 value"));
      await userEvent.type(screen.getByLabelText("Variable 1 value"), bad);
      await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
      expect(screen.getByText("Enter a number."), bad).toBeTruthy();
    }
    expect(fetchMock).not.toHaveBeenCalled();
    await userEvent.clear(screen.getByLabelText("Variable 1 value"));
    await userEvent.type(screen.getByLabelText("Variable 1 value"), "-2.5");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect(await sent()).toMatchObject({ variables: { n: -2.5 } });
  });

  it("reports a missing or duplicate variable name without calling the api", async () => {
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(screen.getByText("Name is required.")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Variable 1 name"), "a");
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 2 name"), " a ");
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(screen.getByText("Duplicate name.")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("removes a variable row", async () => {
    fetchMock.mockResolvedValue(json(200, RESPONSE));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 1 name"), "gone");
    await userEvent.click(screen.getByRole("button", { name: "Add variable" }));
    await userEvent.type(screen.getByLabelText("Variable 2 name"), "kept");
    await userEvent.click(screen.getByRole("button", { name: "Remove variable 1" }));
    expect((screen.getByLabelText("Variable 1 name") as HTMLInputElement).value).toBe("kept");
    expect(screen.queryByLabelText("Variable 2 name")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await screen.findByText("abc123");
    expect((await sent()).variables).toEqual({ kept: "" });
  });

  it("lists a model-level 422 error", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "validation_failed", message: "the request is invalid", errors: [{ loc: ["body"], msg: "Value error, from_e164 must be a number in this tenant", type: "value_error" }] }));
    inTenant();
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText(/from_e164 must be a number in this tenant/)).toBeTruthy();
  });

  it("shows a 404 and a 429 with its wait", async () => {
    inTenant();
    fetchMock.mockResolvedValueOnce(json(404, { code: "not_found", message: "no such agent" }));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText("no such agent")).toBeTruthy();
    fetchMock.mockResolvedValueOnce(json(429, { code: "rate_limited", message: "slow down" }, { "Retry-After": "120" }));
    await userEvent.click(screen.getByRole("button", { name: "Run preview" }));
    expect(await screen.findByText("Too many attempts. Try again in 2 minutes.")).toBeTruthy();
  });
});
