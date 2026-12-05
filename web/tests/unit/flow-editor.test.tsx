// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StepEditor } from "@/components/flow/StepEditor";
import { TenantProvider } from "@/components/shell/TenantContext";

vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="graph" /> }));
vi.mock("@xyflow/react", () => ({ ReactFlow: (props: Record<string, unknown>) => <div data-testid="rf" data-focusable={String(props.nodesFocusable)} />, Background: () => null, MarkerType: { ArrowClosed: "arrowclosed" } }));
vi.mock("@xyflow/react/dist/style.css", () => ({}));
const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const ID = "0198a000-0000-7000-8000-0000000000aa";
const CONFIG = {
  mode: "flow",
  fields: [{ key: "name", type: "string" }],
  flow: {
    initial: "greet",
    nodes: {
      greet: { instructions: "Greet", exits: [{ name: "go", description: "d", to: "book" }] },
      book: { instructions: "Book" },
    },
  },
};
const resource = { id: ID, name: "S", slug: "s", revision: 4, draft_config: CONFIG, current_version_id: null, current_version_no: null };

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme" }, configurable: true });
});
afterEach(() => {
  cleanup();
  refresh.mockReset();
  vi.unstubAllGlobals();
});
const mount = (role: "owner" | "viewer" = "owner", status = "active", res: unknown = resource) =>
  render(
    <TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status }}>
      <StepEditor resource={res as never} />
    </TenantProvider>,
  );
const request = (call: number) => fetchMock.mock.calls[call]![0] as Request;

describe("step editor", () => {
  it("lists steps and a text alternative for the graph", () => {
    mount();
    expect(screen.getByLabelText("Step greet instructions")).toHaveProperty("value", "Greet");
    expect(screen.getByTestId("graph")).toBeTruthy();
    expect(screen.getByText("greet to book on go")).toBeTruthy();
  });

  it("blocks save and shows an error when an exit points at a removed step", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: "Remove step book" }));
    expect(screen.getByText(/exit go of step greet goes to unknown step book/i)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("saves the flow with If-Match and adds a step", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(200, { ...resource, revision: 5 }));
    mount();
    await user.click(screen.getByRole("button", { name: "Add step" }));
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(screen.getByText("Draft saved.")).toBeTruthy());
    const req = request(0);
    expect(req.method).toBe("PUT");
    expect(req.headers.get("If-Match")).toBe("4");
    const body = await req.json();
    expect(Object.keys(body.config.flow.nodes)).toEqual(["greet", "book", "step_3"]);
    expect(body.config.flow.initial).toBe("greet");
    expect(body.config.fields).toEqual(CONFIG.fields);
  });

  it("shows the conflict notice on 412", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(412, { code: "revision_mismatch", message: "stale" })).mockResolvedValueOnce(json(200, { ...resource, revision: 9 }));
    mount();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText(/Someone else saved a newer version/)).toBeTruthy();
  });

  it("shows a network failure and re-enables save", async () => {
    const user = userEvent.setup();
    fetchMock.mockRejectedValueOnce(new TypeError("fail"));
    mount();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save draft" })).toHaveProperty("disabled", false);
  });

  it("is read-only for viewers", () => {
    mount("viewer");
    expect(screen.getByText("You can view this agent but not change it.")).toBeTruthy();
    expect(screen.getByLabelText("Step greet instructions").matches(":disabled")).toBe(true);
  });

  it("frozen tenant is read-only", () => {
    mount("owner", "frozen");
    expect(screen.getByText("This workspace is read-only.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
    expect(screen.getByLabelText("Step greet instructions").matches(":disabled")).toBe(true);
  });

  it("rename commits on blur, rewrites exit targets and the initial step", async () => {
    const user = userEvent.setup();
    mount();
    const input = screen.getByLabelText("Step 2 id");
    await user.clear(input);
    await user.type(input, "reserve");
    expect(screen.getByLabelText("Step greet exit 1 goes to")).toHaveProperty("value", "book");
    await user.tab();
    expect(screen.getByLabelText("Step greet exit 1 goes to")).toHaveProperty("value", "reserve");
    const first = screen.getByLabelText("Step 1 id");
    await user.clear(first);
    await user.type(first, "hello");
    await user.tab();
    expect(screen.getByLabelText("Initial step")).toHaveProperty("value", "hello");
  });

  it("rename shows a message on collision, reserved and invalid ids and keeps the old id", async () => {
    const user = userEvent.setup();
    mount();
    const input = screen.getByLabelText("Step 2 id");
    for (const [typed, msg] of [["greet", /already used/], ["main", /reserved/], ["Bad Id", /lowercase/]] as const) {
      await user.clear(input);
      await user.type(input, typed);
      await user.tab();
      expect(screen.getByText(msg)).toBeTruthy();
    }
    expect(screen.getByLabelText("Step greet exit 1 goes to")).toHaveProperty("value", "book");
  });

  it("reorder moves the step and focus follows its heading", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: "Move step greet down" }));
    expect((screen.getByLabelText("Step 1 id") as HTMLInputElement).value).toBe("book");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Step 2" }));
  });

  it("remove moves focus to a step heading", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: "Remove step book" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Step 1" }));
  });

  it("empty exit name is an error", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole("button", { name: "Add exit to step book" }));
    expect(screen.getByText(/exit name/i)).toBeTruthy();
  });

  it("warns when a step tool is off in the agent built-ins", () => {
    const res = { ...resource, draft_config: { ...CONFIG, tools: { builtins: { transfer_to_human: false } }, flow: { initial: "greet", nodes: { greet: { instructions: "g", tools: ["transfer_to_human"] } } } } };
    mount("owner", "active", res);
    expect(screen.getByText("step greet uses transfer_to_human but tools.builtins.transfer_to_human is off")).toBeTruthy();
  });

  it("shows a 422 field error under the right step", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(422, { code: "validation_error", message: "bad", errors: [{ loc: ["body", "config", "flow", "nodes", "book", "instructions"], msg: "too short", type: "x" }] }));
    mount();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    const step = (await screen.findByText(/too short/)).closest("fieldset")!;
    expect(within(step).getByLabelText("Step book instructions")).toBeTruthy();
  });
});
