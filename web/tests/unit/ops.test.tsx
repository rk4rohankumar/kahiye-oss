// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NumberForm } from "@/components/ops/NumberForm";
import { PlanVsContext } from "@/components/ops/PlanVsContext";
import { RecordingPlayer } from "@/components/ops/RecordingPlayer";
import { SensitivePanel } from "@/components/ops/SensitivePanel";
import { TenantProvider } from "@/components/shell/TenantContext";
import type { components } from "@/lib/api/schema";
import type { Role } from "@/lib/tenant";

type NumberView = components["schemas"]["NumberView"];

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const CALL = "0198a000-0000-7000-8000-0000000000c1";
const CARRIERS = [{ id: "0198a000-0000-7000-8000-0000000000a1", provider: "plivo", auth_id: "MA123" }];
const AGENTS = [{ id: "0198a000-0000-7000-8000-0000000000b1", name: "Support" }];

const SENSITIVE = {
  compiled: { flow: { initial_node: "main", role_message: "You are Riya.", nodes: { main: { functions: [{ name: "hangup", description: "End the call (plan)" }], task_messages: [{ role: "user", content: "Greet the caller" }] }, other: { functions: [], task_messages: [{ role: "user", content: "Not initial" }] } } } },
  events: [
    { seq: 1, type: "llm.context_initial", created_at: "2026-10-22T10:00:00Z", payload: { system: "You are Riya (rendered).", messages: [{ role: "user", content: [{ type: "text", text: "Greet (as sent)" }] }], tools: [{ name: "hangup", description: "End the call", parameters: { type: "object" } }] } },
    { seq: 2, type: "call.answered", created_at: "2026-10-22T10:00:01Z", payload: { a: 1 } },
  ],
  fields: { name: "Asha" },
  routing_trace: { chosen: { language: "en-IN" } },
  turns: [{ seq: 1, role: "assistant", source: "llm", spoken_text: "Hello there", interrupted: true, language: "en-IN", node: "main", latency_ms: 300, t_start_ms: 0, t_end_ms: 900 }],
};

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/calls" }, configurable: true });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const inTenant = (ui: React.ReactElement, role: Role = "analyst") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status: "active" }}>{ui}</TenantProvider>);

describe("call detail sensitive data", () => {
  it("viewer sees no transcript button", () => {
    inTenant(<SensitivePanel callId={CALL} recordingStatus="uploaded" />, "viewer");
    expect(screen.queryByRole("button", { name: /show transcript/i })).toBeNull();
    expect(screen.getByText(/not permitted/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /recording/i })).toBeNull();
  });

  it("sensitive data is fetched only after the click", async () => {
    fetchMock.mockResolvedValue(json(200, SENSITIVE));
    inTenant(<SensitivePanel callId={CALL} recordingStatus="uploaded" />);
    expect(fetchMock).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Show transcript and debug data" }));
    expect(await screen.findByText("Hello there")).toBeTruthy();
    expect((fetchMock.mock.calls[0]![0] as Request).url).toContain(`/v1/calls/${CALL}/sensitive`);
    expect(screen.getByText("call.answered")).toBeTruthy();
    expect(screen.getByText("interrupted")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show transcript and debug data" })).toBeNull();
  });

  it("shows failures and network errors without sticking", async () => {
    inTenant(<SensitivePanel callId={CALL} recordingStatus="none" />);
    fetchMock.mockResolvedValueOnce(json(500, { code: "internal", message: "boom" }));
    await userEvent.click(screen.getByRole("button", { name: "Show transcript and debug data" }));
    expect(await screen.findByText("boom")).toBeTruthy();
    fetchMock.mockRejectedValueOnce(new TypeError("fail"));
    await userEvent.click(screen.getByRole("button", { name: "Show transcript and debug data" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    fetchMock.mockResolvedValueOnce(json(200, SENSITIVE));
    await userEvent.click(screen.getByRole("button", { name: "Show transcript and debug data" }));
    expect(await screen.findByText("Hello there")).toBeTruthy();
  });
});

describe("recording player", () => {
  it("mints a url on click and not on render", async () => {
    fetchMock.mockResolvedValue(json(200, { url: "https://media.test/r.wav?sig=1", expires_at: "2099-01-01T00:00:00Z" }));
    const { container } = inTenant(<RecordingPlayer callId={CALL} />);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(container.querySelector("audio")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Load recording" }));
    const audio = await vi.waitFor(() => {
      const el = container.querySelector("audio");
      if (!el) throw new Error("no audio");
      return el;
    });
    expect(audio.getAttribute("src")).toBe("https://media.test/r.wav?sig=1");
    expect(audio.hasAttribute("controls")).toBe(true);
    expect(screen.getByLabelText("Call recording")).toBe(audio);
    const request = fetchMock.mock.calls[0]![0] as Request;
    expect(request.method).toBe("POST");
    expect(request.url).toContain(`/v1/calls/${CALL}/recording-url`);
  });

  it("mints a fresh url when playback fails after expiry", async () => {
    fetchMock
      .mockResolvedValueOnce(json(200, { url: "https://media.test/a", expires_at: "2099-01-01T00:00:00Z" }))
      .mockResolvedValueOnce(json(200, { url: "https://media.test/b", expires_at: "2099-01-01T00:00:00Z" }));
    const { container } = inTenant(<RecordingPlayer callId={CALL} />);
    await userEvent.click(screen.getByRole("button", { name: "Load recording" }));
    await vi.waitFor(() => expect(container.querySelector("audio")).toBeTruthy());
    fireEvent.error(container.querySelector("audio")!);
    await userEvent.click(await screen.findByRole("button", { name: "Reload recording" }));
    await vi.waitFor(() => expect(container.querySelector("audio")?.getAttribute("src")).toBe("https://media.test/b"));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("mints a fresh url before the current one expires", async () => {
    fetchMock
      .mockResolvedValueOnce(json(200, { url: "https://media.test/a", expires_at: new Date(Date.now() + 31_500).toISOString() }))
      .mockResolvedValueOnce(json(200, { url: "https://media.test/b", expires_at: "2099-01-01T00:00:00Z" }));
    const { container } = inTenant(<RecordingPlayer callId={CALL} />);
    await userEvent.click(screen.getByRole("button", { name: "Load recording" }));
    await vi.waitFor(() => expect(container.querySelector("audio")?.getAttribute("src")).toBe("https://media.test/a"));
    await vi.waitFor(() => expect(container.querySelector("audio")?.getAttribute("src")).toBe("https://media.test/b"), { timeout: 4000 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("button", { name: /recording/i })).toBeNull();
  });

  it("shows a message when there is no recording, and on network failure", async () => {
    inTenant(<RecordingPlayer callId={CALL} />);
    fetchMock.mockResolvedValueOnce(json(404, { code: "no_recording", message: "this call has no recording available" }));
    await userEvent.click(screen.getByRole("button", { name: "Load recording" }));
    expect(await screen.findByText("this call has no recording available")).toBeTruthy();
    fetchMock.mockRejectedValueOnce(new TypeError("fail"));
    await userEvent.click(screen.getByRole("button", { name: "Load recording" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
  });
});

describe("plan vs context", () => {
  it("plan and context_initial render side by side", () => {
    inTenant(
      <PlanVsContext compiled={SENSITIVE.compiled} contextInitial={SENSITIVE.events[0]!.payload} />,
    );
    const plan = screen.getByRole("region", { name: "Compiled plan" });
    const ctx = screen.getByRole("region", { name: "Sent to the model" });
    expect(plan.textContent).toContain("You are Riya.");
    expect(plan.textContent).toContain("main");
    expect(ctx.textContent).toContain("You are Riya (rendered).");
    expect(ctx.textContent).toContain("hangup");
    expect(plan.parentElement).toBe(ctx.parentElement);
    expect(plan.parentElement!.className).toMatch(/md:grid-cols-2/);
  });

  it("shows the initial node's task messages beside the context messages, and tool schemas on both sides", () => {
    inTenant(<PlanVsContext compiled={SENSITIVE.compiled} contextInitial={SENSITIVE.events[0]!.payload} />);
    const plan = screen.getByRole("region", { name: "Compiled plan" });
    const ctx = screen.getByRole("region", { name: "Sent to the model" });
    expect(within(plan).getByText("Greet the caller")).toBeTruthy();
    expect(within(plan).queryByText("Not initial")).toBeNull();
    expect(within(ctx).getByText("Greet (as sent)")).toBeTruthy();
    for (const [side, text] of [[plan, "End the call (plan)"], [ctx, "End the call"]] as const) {
      const details = side.querySelector("details")!;
      expect(details.open).toBe(false);
      expect(within(details).getByText("Tool schemas")).toBeTruthy();
      const json = details.querySelector("pre")!.textContent!;
      expect(JSON.parse(json)[0]).toMatchObject({ name: "hangup", description: text });
    }
  });

  it("says so when the call never reached the model", () => {
    inTenant(<PlanVsContext compiled={null} contextInitial={null} />);
    expect(screen.getAllByText(/not recorded/i).length).toBe(2);
  });
});

describe("number form", () => {
  const fill = async () => {
    await userEvent.selectOptions(screen.getByLabelText("Carrier account"), CARRIERS[0]!.id);
    await userEvent.type(screen.getByLabelText("Phone number"), "+919000000001");
    await userEvent.click(screen.getByLabelText("service"));
  };

  it("number form shows anchoring_refused on the form", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "anchoring_refused", message: "that number is not anchored in India" }));
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} />, "admin");
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Register number" }));
    expect(await screen.findByText("that number is not anchored in India")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry registration" })).toBeNull();
    const body = await (fetchMock.mock.calls[0]![0] as Request).clone().json();
    expect(body).toMatchObject({ e164: "+919000000001", carrier_account_id: CARRIERS[0]!.id, series: "mobile_10d", purposes: ["service"] });
  });

  it("offers a retry after a carrier error and resubmits the same data", async () => {
    fetchMock
      .mockResolvedValueOnce(json(502, { code: "carrier_error", message: "the carrier did not accept the number; try again later" }))
      .mockResolvedValueOnce(json(201, { id: "n1" }));
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} />, "admin");
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Register number" }));
    expect(await screen.findByText(/carrier did not accept/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Retry registration" }));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const second = await (fetchMock.mock.calls[1]![0] as Request).clone().json();
    expect(second).toMatchObject({ e164: "+919000000001" });
    expect(await screen.findByText(/number registered/i)).toBeTruthy();
  });

  it("recovers from a network failure", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("fail"));
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} />, "admin");
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Register number" }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Register number" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("edits reserve slots, inbound and pause with fallback_not_published surfaced", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "fallback_not_published", message: "publish a fallback agent first", errors: [{ loc: ["body", "inbound_enabled"], msg: "publish a fallback agent first", type: "fallback_not_published" }] }));
    const number: NumberView = { id: "n1", e164: "+919000000001", alias: null, carrier_account_id: CARRIERS[0]!.id, inbound_default_agent_id: null, inbound_enabled: false, inbound_reserve_slots: 2, paused_at: null, purposes: ["service"], series: "mobile_10d" };
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} number={number} />, "admin");
    await userEvent.click(screen.getByLabelText("Inbound enabled"));
    await userEvent.click(screen.getByRole("button", { name: "Save number" }));
    expect((await screen.findAllByText("publish a fallback agent first")).length).toBeGreaterThan(0);
    const request = fetchMock.mock.calls[0]![0] as Request;
    expect(request.method).toBe("PATCH");
    expect(await request.clone().json()).toMatchObject({ inbound_enabled: true, inbound_reserve_slots: 2, paused: false });
  });

  const EDITED: NumberView = { id: "n1", e164: "+919000000001", alias: null, carrier_account_id: CARRIERS[0]!.id, inbound_default_agent_id: AGENTS[0]!.id, inbound_enabled: true, inbound_reserve_slots: 2, paused_at: null, purposes: ["service"], series: "mobile_10d" };
  const patched = async () => (await (fetchMock.mock.calls[0]![0] as Request).clone().json()) as Record<string, unknown>;

  it("an edit that leaves the default agent alone does not send it", async () => {
    fetchMock.mockResolvedValue(json(200, EDITED));
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} number={EDITED} />, "admin");
    await userEvent.click(screen.getByLabelText("Paused"));
    await userEvent.click(screen.getByRole("button", { name: "Save number" }));
    await screen.findByText("Number saved.");
    const body = await patched();
    expect(body).not.toHaveProperty("inbound_default_agent_id");
    expect(body).toMatchObject({ paused: true });
  });

  it("sends the default agent when it changes, including to none", async () => {
    fetchMock.mockResolvedValue(json(200, EDITED));
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} number={EDITED} />, "admin");
    await userEvent.selectOptions(screen.getByLabelText("Default agent"), "");
    await userEvent.click(screen.getByRole("button", { name: "Save number" }));
    await screen.findByText("Number saved.");
    expect(await patched()).toMatchObject({ inbound_default_agent_id: null });
  });

  it("keeps a current default agent that is missing from the list as an option", async () => {
    fetchMock.mockResolvedValue(json(200, EDITED));
    const gone = { ...EDITED, inbound_default_agent_id: "0198a000-0000-7000-8000-0000000000b9" };
    inTenant(<NumberForm carriers={CARRIERS} agents={AGENTS} number={gone} />, "admin");
    const select = screen.getByLabelText("Default agent") as HTMLSelectElement;
    expect(select.value).toBe(gone.inbound_default_agent_id);
    expect(screen.getByRole("option", { name: /current agent/i })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Save number" }));
    await screen.findByText("Number saved.");
    expect(await patched()).not.toHaveProperty("inbound_default_agent_id");
  });

  it("when agents failed to load, disables the select, omits the field and says so", async () => {
    fetchMock.mockResolvedValue(json(200, EDITED));
    inTenant(<NumberForm carriers={CARRIERS} agents={null} number={EDITED} />, "admin");
    expect((screen.getByLabelText("Default agent") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByText(/could not load agents/i)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Save number" }));
    await screen.findByText("Number saved.");
    expect(await patched()).not.toHaveProperty("inbound_default_agent_id");
  });

  it("registration without loaded agents omits the default agent", async () => {
    fetchMock.mockResolvedValue(json(201, { id: "n1" }));
    inTenant(<NumberForm carriers={CARRIERS} agents={null} />, "admin");
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Register number" }));
    await screen.findByText(/number registered/i);
    expect(await patched()).not.toHaveProperty("inbound_default_agent_id");
  });
});
