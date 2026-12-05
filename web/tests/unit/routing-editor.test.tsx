// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import RoutingPage from "@/app/(app)/[tenant]/routing/page";
import { RuleEditor, type Choice } from "@/components/routing/RuleEditor";
import { AppNav } from "@/components/shell/AppNav";
import { TenantProvider } from "@/components/shell/TenantContext";
import type { RoutingField, RuleSetRevision, RuleSetView } from "@/lib/routing";
import type { Role } from "@/lib/tenant";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
const GET = vi.fn();
let pageRole: Role = "editor";
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role: pageRole, status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const SUPPORT = "0198a000-0000-7000-8000-0000000000a1";
const SALES = "0198a000-0000-7000-8000-0000000000a2";
const DRAFTY = "0198a000-0000-7000-8000-0000000000a3";
const RIYA = "0198a000-0000-7000-8000-0000000000b1";

const AGENTS: Choice[] = [
  { id: SUPPORT, name: "Support", published: true },
  { id: SALES, name: "Sales", published: true },
  { id: DRAFTY, name: "Drafty", published: false },
];
const PERSONAS: Choice[] = [{ id: RIYA, name: "Riya", published: true }];
const FIELDS: RoutingField[] = [
  { field: "call.direction", type: "enum", label: "Call direction", ops: ["eq", "neq", "in", "not_in", "exists", "missing"], enum_values: ["inbound", "outbound"] },
  { field: "contact.calls_count", type: "number", label: "Calls so far", ops: ["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing"] },
  { field: "callee.attributes.segment", type: "string", label: "Segment", ops: ["eq", "neq", "in", "not_in", "exists", "missing", "contains", "starts_with"] },
];
const RULES: RuleSetView = {
  ruleset_version: 3,
  default_agent_id: SUPPORT,
  warnings: [],
  rules: [
    {
      id: "r1",
      name: "Premium inbound",
      enabled: true,
      agent_id: SALES,
      persona_id: RIYA,
      variables: { priority: "high" },
      conditions: { all: [{ field: "call.direction", op: "eq", value: "inbound" }, { field: "callee.attributes.segment", op: "eq", value: "premium" }] },
    },
    { id: "r2", name: "Frequent", enabled: true, agent_id: SUPPORT, persona_id: null, variables: {}, conditions: { field: "contact.calls_count", op: "gte", value: 3 } },
  ],
};
const HISTORY: RuleSetRevision[] = [
  { ruleset_version: 2, replaced_at: "2026-10-24T10:00:00Z", actor_kind: "user", actor_label: "a@example.com", default_agent_id: SALES, rules: [] },
];

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/routing" }, configurable: true });
});
afterEach(() => {
  cleanup();
  GET.mockReset();
  vi.unstubAllGlobals();
});

const editor = (role: Role = "owner", initial: RuleSetView = RULES, history: RuleSetRevision[] | null = HISTORY) =>
  render(
    <TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status: "active" }}>
      <RuleEditor initial={initial} fields={FIELDS} agents={AGENTS} personas={PERSONAS} history={history} />
    </TenantProvider>,
  );
const card = (name: RegExp) => screen.getByRole("region", { name });
const request = () => fetchMock.mock.calls[0]![0] as Request;
const sent = async () => (await request().clone().json()) as { rules: { name: string; id?: string; conditions: unknown; persona_id?: string | null; variables: unknown }[]; default_agent_id: string };
const save = () => userEvent.click(screen.getByRole("button", { name: "Save rules" }));

describe("routing editor", () => {
  it("moves a rule down with the keyboard button and saves the new order", async () => {
    fetchMock.mockResolvedValue(json(200, { ...RULES, ruleset_version: 4, rules: [RULES.rules[1], RULES.rules[0]] }));
    editor();
    const first = card(/Rule 1/);
    within(first).getByRole("button", { name: /^Move down/ }).focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getAllByRole("region", { name: /^Rule \d/ }).map((r) => within(r).getByLabelText("Name") as HTMLInputElement).map((i) => i.value)).toEqual([
      "Frequent",
      "Premium inbound",
    ]);
    await save();
    expect(request().method).toBe("PUT");
    expect(request().headers.get("If-Match")).toBe("3");
    const body = await sent();
    expect(body.rules.map((r) => r.name)).toEqual(["Frequent", "Premium inbound"]);
    expect(body.rules[0]!.conditions).toEqual({ field: "contact.calls_count", op: "gte", value: 3 });
    expect(body.rules[1]).toMatchObject({ id: "r1", persona_id: RIYA, variables: { priority: "high" } });
    expect(body.default_agent_id).toBe(SUPPORT);
    expect(await screen.findByText("Rules saved.")).toBeTruthy();
  });

  it("keeps edits on 412", async () => {
    fetchMock.mockResolvedValueOnce(json(412, { code: "ruleset_version_mismatch", message: "the rules are at version 5" }));
    editor();
    const name = within(card(/Rule 1/)).getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Gold members");
    await save();
    expect(await screen.findByText("Rules changed elsewhere. Reload to see them.")).toBeTruthy();
    expect((within(card(/Rule 1/)).getByLabelText("Name") as HTMLInputElement).value).toBe("Gold members");

    fetchMock.mockResolvedValueOnce(json(200, { ...RULES, ruleset_version: 5 }));
    await userEvent.click(screen.getByRole("button", { name: "Keep my edits" }));
    expect(await screen.findByText(/Press Save rules to replace the other changes with yours/)).toBeTruthy();
    expect((within(card(/Rule 1/)).getByLabelText("Name") as HTMLInputElement).value).toBe("Gold members");
    fetchMock.mockResolvedValueOnce(json(200, { ...RULES, ruleset_version: 6 }));
    await save();
    expect((fetchMock.mock.calls[2]![0] as Request).headers.get("If-Match")).toBe("5");
  });

  it("shows a 422 issue under the right condition", async () => {
    fetchMock.mockResolvedValue(
      json(422, {
        code: "validation_failed",
        message: "the rules have errors",
        errors: [
          { loc: ["body", "rules", 0, "conditions", "all", 1, "value"], msg: "Values of callee.attributes.segment must be of type string.", type: "value_type" },
          { loc: ["body", "rules", 1, "agent_id"], msg: "The agent has no published version.", type: "agent_not_published" },
          { loc: ["body", "default_agent_id"], msg: "The default agent needs a published version.", type: "default_not_runnable" },
        ],
      }),
    );
    editor();
    await save();
    const condition = await within(card(/Rule 1/)).findByRole("group", { name: "Condition 2" });
    const value = within(condition).getByLabelText("Value");
    expect(value.getAttribute("aria-invalid")).toBe("true");
    expect(within(condition).getByText("Values of callee.attributes.segment must be of type string.")).toBeTruthy();
    expect(within(within(card(/Rule 1/)).getByRole("group", { name: "Condition 1" })).queryByText(/must be of type/)).toBeNull();
    expect(within(card(/Rule 2/)).getByText("The agent has no published version.")).toBeTruthy();
    expect(within(card(/Everyone else/)).getByText("The default agent needs a published version.")).toBeTruthy();
  });

  it("never lets the default row be removed or dragged", async () => {
    fetchMock.mockResolvedValue(json(200, RULES));
    const { container } = editor();
    const fallback = card(/Everyone else/);
    expect(fallback.querySelector("[draggable=true]")).toBeNull();
    expect(within(fallback).queryByRole("button", { name: /Delete|Move/ })).toBeNull();
    expect(within(card(/Rule 2/)).getByRole("button", { name: /^Move down/ }).hasAttribute("disabled")).toBe(true);
    const handles = container.querySelectorAll("[draggable=true]");
    expect(handles).toHaveLength(2);
    expect(handles[0]!.getAttribute("aria-roledescription")).toBe("sortable");
    fireEvent.dragStart(handles[0]!);
    fireEvent.dragOver(fallback);
    fireEvent.drop(fallback);
    await save();
    expect((await sent()).rules.map((r) => r.name)).toEqual(["Premium inbound", "Frequent"]);
  });

  it("reorders by dragging a handle onto another rule", async () => {
    editor();
    const handles = document.querySelectorAll("[draggable=true]");
    fireEvent.dragStart(handles[1]!);
    fireEvent.dragOver(card(/Rule 1/));
    fireEvent.drop(card(/Rule 1/));
    expect((within(card(/Rule 1/)).getByLabelText("Name") as HTMLInputElement).value).toBe("Frequent");
  });

  it("offers only published agents and the catalogue's operators", async () => {
    editor();
    const rule = card(/Rule 2/);
    const agent = within(rule).getByLabelText("Agent");
    expect(within(agent).queryByRole("option", { name: "Drafty" })).toBeNull();
    const op = within(within(rule).getByRole("group", { name: "Condition 1" })).getByLabelText("Operator");
    expect(within(op).getAllByRole("option").map((o) => o.getAttribute("value"))).toEqual(["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte", "between", "exists", "missing"]);
    await userEvent.selectOptions(op, "between");
    expect(within(within(rule).getByRole("group", { name: "Condition 1" })).getByLabelText("From")).toBeTruthy();
  });

  it("adds, nests and removes conditions; hides Add group at depth 3", async () => {
    fetchMock.mockResolvedValue(json(200, RULES));
    editor();
    const rule = card(/Rule 2/);
    await userEvent.click(within(rule).getByRole("button", { name: "Add group" }));
    const nested = within(rule).getByRole("group", { name: "Group 2" });
    expect(within(nested).queryByRole("button", { name: "Add group" })).toBeNull();
    await userEvent.click(within(nested).getByRole("button", { name: "Add condition" }));
    await userEvent.click(within(rule).getAllByRole("button", { name: "Remove condition" })[0]!);
    await save();
    const conditions = (await sent()).rules[1]!.conditions as { all: unknown[] };
    expect(conditions.all).toHaveLength(1);
    expect(conditions.all[0]).toMatchObject({ any: [{ field: "call.direction", op: "eq", value: "inbound" }, { field: "call.direction" }] });
  });

  it("adds and deletes rules", async () => {
    fetchMock.mockResolvedValue(json(200, RULES));
    editor();
    await userEvent.click(within(card(/Rule 1/)).getByRole("button", { name: /^Delete rule/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add rule" }));
    const added = card(/Rule 2/);
    await userEvent.type(within(added).getByLabelText("Name"), "Weekend");
    await save();
    const body = await sent();
    expect(body.rules.map((r) => r.name)).toEqual(["Frequent", "Weekend"]);
    expect(body.rules[1]).not.toHaveProperty("id");
    expect(body.rules[1]!.conditions).toEqual({ field: "call.direction", op: "eq", value: "inbound" });
  });

  it("shows stored warnings and errors as badges on their rule", () => {
    editor("owner", {
      ...RULES,
      warnings: [
        { loc: ["rules", 0, "conditions", "all", 0], code: "rule_agent_direction_mismatch", message: "Agent sales takes only outbound calls.", severity: "warning" },
        { loc: ["rules", 1, "agent_id"], code: "agent_not_published", message: "The agent has no published version.", severity: "error" },
      ],
    });
    expect(within(card(/Rule 1/)).getByText(/Agent sales takes only outbound calls/)).toBeTruthy();
    expect(within(card(/Rule 2/)).getByText(/The agent has no published version/)).toBeTruthy();
    expect(screen.getByText(/Saved rules have errors \(1 rule as last saved\)/)).toBeTruthy();
  });

  it("maps a 422 on a leaf inside a negated group onto that leaf", async () => {
    const segment = (value: string) => ({ field: "callee.attributes.segment", op: "eq" as const, value });
    const negated: RuleSetView = {
      ...RULES,
      rules: [{ ...RULES.rules[1]!, conditions: { all: [segment("a"), { not: { any: [segment("b"), { field: "callee.attributes.segment", op: "in", value: [] }] } }] } }],
    };
    fetchMock.mockResolvedValue(
      json(422, {
        code: "validation_failed",
        message: "the request is invalid",
        errors: [{ loc: ["body", "rules", 0, "conditions", "all", 1, "not", "any", 1, "value"], msg: "Value error, in takes a list of 1-50 scalar values", type: "value_error" }],
      }),
    );
    editor("owner", negated);
    await save();
    const target = await within(card(/Rule 1/)).findByRole("group", { name: "Condition 2.2" });
    expect(within(target).getByText(/in takes a list of 1-50 scalar values/)).toBeTruthy();
    expect(within(within(card(/Rule 1/)).getByRole("group", { name: "Condition 2.1" })).queryByText(/takes a list/)).toBeNull();
    expect(screen.queryByText(/conditions\.all\.1/)).toBeNull();
  });

  it("disables Add condition at 20 conditions", () => {
    const many = Array.from({ length: 20 }, (_, i) => ({ field: "contact.calls_count", op: "eq" as const, value: i }));
    editor("owner", { ...RULES, rules: [{ ...RULES.rules[1]!, conditions: { all: many } }] });
    const rule = card(/Rule 1/);
    expect(within(rule).getByRole("button", { name: "Add condition" }).hasAttribute("disabled")).toBe(true);
    expect(within(rule).getByText("A rule can have at most 20 conditions.")).toBeTruthy();
  });

  it("shows a stored operator the field does not allow, flagged", () => {
    editor("owner", { ...RULES, rules: [{ ...RULES.rules[1]!, conditions: { field: "call.direction", op: "gt", value: "inbound" } }] });
    const op = within(within(card(/Rule 1/)).getByRole("group", { name: "Condition 1" })).getByLabelText("Operator") as HTMLSelectElement;
    expect(op.value).toBe("gt");
    expect(within(op).getByRole("option", { name: /is more than \(not allowed for this field\)/ })).toBeTruthy();
  });

  it("never lets the last condition go, also inside the only nested group", async () => {
    const pair = [{ field: "contact.calls_count", op: "eq" as const, value: 1 }, { field: "contact.calls_count", op: "eq" as const, value: 2 }];
    editor("owner", { ...RULES, rules: [{ ...RULES.rules[1]!, conditions: { all: [{ any: pair }] } }] });
    const rule = card(/Rule 1/);
    expect(within(rule).queryByRole("button", { name: "Remove group" })).toBeNull();
    await userEvent.click(within(rule).getAllByRole("button", { name: "Remove condition" })[0]!);
    expect(within(rule).queryByRole("button", { name: "Remove condition" })).toBeNull();
    expect(within(rule).queryByRole("button", { name: "Remove group" })).toBeNull();
  });

  it("keeps a condition row mounted (and its typing) when an earlier row is removed", async () => {
    editor();
    const rule = card(/Rule 1/);
    const second = within(within(rule).getByRole("group", { name: "Condition 2" })).getByLabelText("Value");
    await userEvent.click(within(within(rule).getByRole("group", { name: "Condition 1" })).getByRole("button", { name: "Remove condition" }));
    expect(within(within(rule).getByRole("group", { name: "Condition 1" })).getByLabelText("Value")).toBe(second);
  });

  it("accepts drops only while a rule is being dragged", () => {
    editor();
    const target = card(/Rule 1/);
    expect(fireEvent.dragOver(target)).toBe(true);
    const handle = document.querySelectorAll("[draggable=true]")[1]!;
    fireEvent.dragStart(handle);
    expect(fireEvent.dragOver(target)).toBe(false);
    fireEvent.dragEnd(handle);
    expect(fireEvent.dragOver(target)).toBe(true);
    expect(fireEvent.drop(target)).toBe(true);
    expect((within(card(/Rule 1/)).getByLabelText("Name") as HTMLInputElement).value).toBe("Premium inbound");
  });

  it("shows a network failure and lets Save be pressed again", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    editor();
    await save();
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save rules" }).hasAttribute("disabled")).toBe(false);
  });

  it("loads a history version into the editor without saving", async () => {
    editor();
    await userEvent.click(screen.getByText(/Earlier versions/));
    await userEvent.click(screen.getByRole("button", { name: "Load into editor: version 2" }));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.queryAllByRole("region", { name: /^Rule \d/ })).toHaveLength(0);
    expect((within(card(/Everyone else/)).getByLabelText("Default agent") as HTMLSelectElement).value).toBe(SALES);
    expect(screen.getByText(/Version 2 is in the editor/)).toBeTruthy();
  });

  it("is read-only without config:write", () => {
    editor("viewer");
    expect(screen.queryByRole("button", { name: "Save rules" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Move|Delete|Add/ })).toBeNull();
    expect((within(card(/Rule 1/)).getByLabelText("Name") as HTMLInputElement).disabled).toBe(true);
    expect(document.querySelector("[draggable=true]")).toBeNull();
  });
});

describe("routing page", () => {
  const ok = (data: unknown) => ({ data, error: undefined, response: new Response(null, { status: 200 }) });
  const failed = { data: undefined, error: { code: "x", message: "boom" }, response: new Response(null, { status: 500 }) };
  const CONFIGS = [{ id: SUPPORT, name: "Support", slug: "support", revision: 1, current_version_id: "v1", current_version_no: 1, draft_config: {} }];
  const respond = (rules: unknown) =>
    GET.mockImplementation(async (path: string) => {
      if (path === "/v1/routing/rules") return rules;
      if (path === "/v1/routing/fields") return ok(FIELDS);
      if (path === "/v1/routing/rules/history") return ok([]);
      if (path === "/v1/numbers") return ok([]);
      return ok(CONFIGS);
    });
  const page = async (role: Role) => {
    pageRole = role;
    const ui = await RoutingPage({ params: Promise.resolve({ tenant: "acme" }) });
    render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status: "active" }}>{ui}</TenantProvider>);
  };

  it("shows an Alert when the rules fail to load", async () => {
    respond(failed);
    await page("editor");
    expect(screen.getByRole("alert").textContent).toMatch(/Could not load the routing rules/);
    expect(screen.queryByRole("button", { name: "Save rules" })).toBeNull();
  });

  it("gives viewers a read-only view without the simulator", async () => {
    respond(ok({ ...RULES, rules: [], default_agent_id: SUPPORT }));
    await page("viewer");
    expect(screen.getByText(/You can view the rules/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Simulator" })).toBeNull();
    expect(screen.getByText(/missing or has the wrong type is false/)).toBeTruthy();
  });

  it("tells the simulator about unsaved edits and guards leaving the page", async () => {
    respond(ok(RULES));
    await page("editor");
    expect(screen.queryByText(/You have unsaved edits/)).toBeNull();
    const name = within(card(/Rule 1/)).getByLabelText("Name");
    await userEvent.type(name, "!");
    expect(screen.getByText("You have unsaved edits; the simulator uses the saved rules.")).toBeTruthy();
    const leaving = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(leaving);
    expect(leaving.defaultPrevented).toBe(true);
    await userEvent.type(name, "{Backspace}");
    expect(screen.queryByText(/You have unsaved edits/)).toBeNull();
    const staying = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(staying);
    expect(staying.defaultPrevented).toBe(false);
  });

  it("gives editors the simulator", async () => {
    respond(ok({ ...RULES, rules: [], default_agent_id: SUPPORT }));
    await page("editor");
    expect(screen.getByRole("heading", { name: "Simulator" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save rules" })).toBeTruthy();
  });

  it("lists Routing after Personas in the nav", () => {
    render(<AppNav slug="acme" role="viewer" />);
    const labels = within(screen.getByRole("navigation", { name: "Main" })).getAllByRole("link").map((l) => l.textContent);
    expect(labels.indexOf("Routing")).toBe(labels.indexOf("Personas") + 1);
  });
});
