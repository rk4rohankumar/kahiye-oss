// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentForm } from "@/components/agents/AgentForm";
import { AudioBadges } from "@/components/agents/AudioBadges";
import { TenantProvider } from "@/components/shell/TenantContext";
import AgentsPage from "@/app/(app)/[tenant]/agents/page";

const GET = vi.fn();
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role: "owner", status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));
const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const ID = "0198a000-0000-7000-8000-0000000000aa";
const PERSONA = "0198a000-0000-7000-8000-0000000000cc";
const PERSONAS = [{ id: PERSONA, name: "Riya" }];
const CONFIG = {
  schema_version: 1,
  purpose: "service",
  disclosure_purpose: { "en-IN": "help with your order", "hi-IN": "aapke order mein madad" },
  directions: ["inbound"],
  mode: "simple",
  languages: { default: "en-IN", allowed: ["en-IN", "hi-IN"], code_switch: "none" },
  instructions: "Be helpful.",
  goals: [{ id: "greet", text: "Greet the caller", required: true }],
  tools: { tenant: [], builtins: { transfer_to_human: true, switch_language: false, schedule_callback: false, send_link: false } },
  default_persona_id: PERSONA,
};
const resource = (config: Record<string, unknown> = CONFIG, revision = 3) => ({ id: ID, name: "Support", slug: "support", revision, draft_config: config, current_version_id: null, current_version_no: null });

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/agents" }, configurable: true });
});
afterEach(() => {
  cleanup();
  GET.mockReset();
  refresh.mockReset();
  vi.unstubAllGlobals();
});

const inTenant = (ui: React.ReactNode, role: "owner" | "viewer" = "owner", status = "active") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status }}>{ui}</TenantProvider>);
const request = (call: number) => fetchMock.mock.calls[call]![0] as Request;
const row = (over: Record<string, number> = {}) => ({ persona_version_id: ID, persona_slug: "riya", locale: "en-IN", ready: 4, pending: 0, failed: 0, missing: 0, ...over });

describe("agent builder", () => {
  it("simple mode shows goals and hides the flow tab link", () => {
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    expect(screen.getByLabelText("Goal 1 text")).toHaveProperty("value", "Greet the caller");
    expect(screen.queryByRole("link", { name: /flow/i })).toBeNull();
    cleanup();
    inTenant(<AgentForm mode="edit" resource={resource({ ...CONFIG, mode: "flow", goals: [], flow: { initial: "a", nodes: { a: { instructions: "x" } } } })} personas={PERSONAS} />);
    expect(screen.queryByLabelText("Goal 1 text")).toBeNull();
    expect(screen.getByRole("link", { name: /flow/i }).getAttribute("href")).toBe(`/acme/agents/${ID}/flow`);
  });

  it("disclosure_purpose gets one input per allowed locale", async () => {
    const user = userEvent.setup();
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    expect(screen.getByLabelText("Disclosure purpose (en-IN)")).toHaveProperty("value", "help with your order");
    expect(screen.getByLabelText("Disclosure purpose (hi-IN)")).toBeTruthy();
    const allowed = screen.getByLabelText("Allowed languages");
    await user.clear(allowed);
    await user.type(allowed, "en-IN");
    expect(screen.queryByLabelText("Disclosure purpose (hi-IN)")).toBeNull();
  });

  it("schedule_callback and send_link toggles are disabled", () => {
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    expect(screen.getByLabelText(/Schedule a callback/)).toHaveProperty("disabled", true);
    expect(screen.getByLabelText(/Send a link/)).toHaveProperty("disabled", true);
    expect(screen.getAllByText("Available in a later release")).toHaveLength(2);
    expect(screen.getByLabelText(/Transfer to a human/)).toHaveProperty("disabled", false);
    expect(screen.getByLabelText(/Switch language/)).toHaveProperty("disabled", false);
  });

  it("disables the test call while the draft has unsaved edits", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(200, resource({ ...CONFIG, instructions: "Be brief." }, 4)));
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    const testCall = screen.getByRole("button", { name: "Test call" });
    expect(testCall).toHaveProperty("disabled", false);
    expect(screen.queryByText("Save the draft to test it")).toBeNull();
    const instructions = screen.getByLabelText("Instructions");
    await user.clear(instructions);
    await user.type(instructions, "Be brief.");
    expect(testCall).toHaveProperty("disabled", true);
    expect(screen.getByText("Save the draft to test it")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    await screen.findByText("Draft saved.");
    expect(screen.getByRole("button", { name: "Test call" })).toHaveProperty("disabled", false);
  });

  it("has no test call while creating an agent or for a viewer", () => {
    inTenant(<AgentForm mode="create" personas={PERSONAS} />);
    expect(screen.queryByRole("button", { name: "Test call" })).toBeNull();
    cleanup();
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />, "viewer");
    expect(screen.queryByRole("button", { name: "Test call" })).toBeNull();
  });

  it("keeps edits on revision mismatch", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(412, { code: "revision_mismatch", message: "stale" }));
    fetchMock.mockResolvedValueOnce(json(200, { ...resource({ ...CONFIG, instructions: "Theirs." }, 4) }));
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    const box = screen.getByLabelText("Instructions");
    await user.clear(box);
    await user.type(box, "Mine.");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    const sent = request(0);
    expect(sent.method).toBe("PUT");
    expect(sent.headers.get("If-Match")).toBe("3");
    expect(((await sent.clone().json()) as { config: { instructions: string } }).config.instructions).toBe("Mine.");
    expect((await screen.findByText(/Someone else saved a newer version/)).textContent).toContain("Your edits are still in the form");
    expect((screen.getByLabelText("Instructions") as HTMLTextAreaElement).value).toBe("Mine.");
    expect(await screen.findByText("Their version compared with yours:")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Keep my edits and overwrite theirs" }));
    fetchMock.mockResolvedValueOnce(json(200, resource(CONFIG, 5)));
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    await screen.findByText("Draft saved.");
    expect(request(2).headers.get("If-Match")).toBe("4");
  });

  it("shows a network message when save rejects and does not stick", async () => {
    const user = userEvent.setup();
    fetchMock.mockRejectedValueOnce(new TypeError("down"));
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Could not reach the server. Try again.");
    expect(screen.getByRole("button", { name: "Save draft" })).toHaveProperty("disabled", false);
  });

  it("is read-only for viewers", () => {
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />, "viewer");
    expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
  });

  it("audio badge reads ready only when every clip is ready", () => {
    const { rerender } = render(<AudioBadges rows={[row(), row({ ready: 3 })]} />);
    expect(screen.getByText("Audio ready")).toBeTruthy();
    rerender(<AudioBadges rows={[row(), row({ pending: 2, missing: 1 })]} />);
    expect(screen.getByText("Audio pending (3)")).toBeTruthy();
    rerender(<AudioBadges rows={[row({ failed: 2 }), row({ pending: 1 })]} />);
    expect(screen.getByText("Audio failed (2)")).toBeTruthy();
    expect(screen.queryByText("Audio ready")).toBeNull();
    rerender(<AudioBadges rows={null} />);
    expect(screen.getByText("Audio status unavailable")).toBeTruthy();
  });

  it("agents list shows an alert when the load fails and badges per agent otherwise", async () => {
    GET.mockResolvedValue({ data: undefined, response: new Response(null, { status: 500 }) });
    render(await AgentsPage({ params: Promise.resolve({ tenant: "acme" }) }));
    expect(screen.getByRole("alert").textContent).toContain("Could not load agents");
    cleanup();
    GET.mockImplementation(async (path: string) =>
      path === "/v1/agents"
        ? { data: [{ ...resource(), current_version_no: 2, current_version_id: "v" }], response: new Response() }
        : path.endsWith("/audio")
          ? { data: [row()], response: new Response() }
          : { data: { id: "v", version_no: 2, config: { ...CONFIG, instructions: "Old." } }, response: new Response() },
    );
    render(await AgentsPage({ params: Promise.resolve({ tenant: "acme" }) }));
    const item = screen.getByRole("link", { name: "Support" }).closest("li")!;
    expect(within(item).getByText("Version 2")).toBeTruthy();
    expect(within(item).getByText("Audio ready")).toBeTruthy();
    expect(within(item).getByText("Draft ahead of published")).toBeTruthy();
  });
});

describe("agent builder fix round 1", () => {
  const EXTRA = {
    ...CONFIG,
    post_identity_context: "ctx",
    variables: [{ key: "n", type: "number", default: 5, required: false, description: "" }, { key: "b", type: "boolean", default: true }],
    disclosure_template: { "en-IN": "Hi" },
    send_link_templates: [{ key: "t", channel: "sms", text: "x", url: "https://x.test" }],
    fields: [
      { key: "a", type: "enum", enum_values: ["x", "y"] },
      { key: "b2", type: "enum", enum_values: ["p", "q"] },
    ],
    outcomes: [{ key: "done", description: "" }],
    opening: { mode: "agent_first", wait_s: 1 },
    memory: { read: true, write: false },
    voicemail: { action: "hangup", text: {} },
    stt: { prompt: "hello" },
    turn_profile: { name: "default" },
    llm: { model: "claude-haiku-4-5", max_tokens: 200, extra_key: 1 },
    limits: { max_duration_s: 600, silence_probe_s: 8, max_probes: 2 },
    transfer: { targets: [] },
    escalation: { enabled: false, warm_transfer: true, notify_sms: true, extra_phrases: {} },
    identity: { check: "none", on_denied: "end_call" },
    recording: "tenant_default",
    tools: { tenant: [PERSONA], builtins: { transfer_to_human: true, switch_language: false, schedule_callback: true, send_link: false } },
    unknown_future_key: { a: [1, 2] },
  };

  it("removing the first enum field keeps the remaining enum text", async () => {
    const user = userEvent.setup();
    inTenant(<AgentForm mode="edit" resource={resource(EXTRA)} personas={PERSONAS} />);
    expect(screen.getByLabelText("Field 2 allowed values")).toHaveProperty("value", "p, q");
    await user.click(screen.getByRole("button", { name: "Remove field 1" }));
    expect(screen.getByLabelText("Field 1 allowed values")).toHaveProperty("value", "p, q");
    expect(screen.getByLabelText("Field 1 key")).toHaveProperty("value", "b2");
  });

  it("round-trips every non-form key and changes only the edited field", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(200, resource(EXTRA, 4)));
    inTenant(<AgentForm mode="edit" resource={resource(EXTRA)} personas={PERSONAS} />);
    const box = screen.getByLabelText("Instructions");
    await user.clear(box);
    await user.type(box, "Changed.");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    const body = (await request(0).json()) as { config: unknown };
    expect(body.config).toEqual({ ...EXTRA, instructions: "Changed." });
  });

  it("builtins already on stay checked and can be turned off but not on", async () => {
    const user = userEvent.setup();
    inTenant(<AgentForm mode="edit" resource={resource(EXTRA)} personas={PERSONAS} />);
    const cb = screen.getByLabelText(/Schedule a callback/);
    expect(cb).toHaveProperty("checked", true);
    expect(cb).toHaveProperty("disabled", false);
    await user.click(cb);
    expect(cb).toHaveProperty("checked", false);
    expect(cb).toHaveProperty("disabled", true);
    expect(screen.getAllByText("Available in a later release")).toHaveLength(2);
  });

  it("number inputs can be cleared and retyped; boolean default is a select", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(200, resource(EXTRA, 4)));
    inTenant(<AgentForm mode="edit" resource={resource(EXTRA)} personas={PERSONAS} />);
    const limit = screen.getByLabelText("Maximum call length (seconds)");
    await user.clear(limit);
    expect(limit).toHaveProperty("value", "");
    await user.type(limit, "300");
    const def = screen.getByLabelText("Variable 1 default");
    await user.clear(def);
    await user.type(def, "7.5");
    expect(screen.getByLabelText("Variable 2 default").tagName).toBe("SELECT");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    const cfg = ((await request(0).json()) as { config: { limits: { max_duration_s: number }; variables: { default: unknown }[] } }).config;
    expect(cfg.limits.max_duration_s).toBe(300);
    expect(cfg.variables[0]!.default).toBe(7.5);
    expect(cfg.variables[1]!.default).toBe(true);
  });

  it("create maps slug_taken and 422 field errors", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(409, { code: "slug_taken", message: "taken" }));
    inTenant(<AgentForm mode="create" personas={PERSONAS} />);
    await user.type(screen.getByLabelText("Name"), "A");
    await user.type(screen.getByLabelText("Slug"), "a");
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    expect(await screen.findByText("taken", { selector: "p" })).toBeTruthy();
    expect(request(0).url).toContain("/v1/agents");
    fetchMock.mockResolvedValueOnce(json(422, { code: "validation_error", message: "bad", errors: [{ loc: ["body", "config", "instructions"], msg: "too short", type: "x" }] }));
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    expect(await screen.findByText(/too short/)).toBeTruthy();
  });

  it("shows an alert when the comparison fetch fails after a 412", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(412, { code: "revision_mismatch", message: "stale" }));
    fetchMock.mockRejectedValueOnce(new TypeError("down"));
    inTenant(<AgentForm mode="edit" resource={resource()} personas={PERSONAS} />);
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Keep my edits and overwrite theirs" })).toBeNull();
  });

  it("detail page throws on a failed load instead of rendering empty", async () => {
    const { default: AgentPage } = await import("@/app/(app)/[tenant]/agents/[id]/page");
    GET.mockResolvedValue({ data: undefined, response: new Response(null, { status: 500 }) });
    await expect(AgentPage({ params: Promise.resolve({ tenant: "acme", id: ID }) })).rejects.toThrow("GET agent returned 500");
  });
});

describe("slug hint", () => {
  it("describes the server's identifier pattern, not hyphens", () => {
    inTenant(<AgentForm mode="create" personas={[]} />);
    expect(screen.getByText("Lowercase letters, numbers and underscores, starting with a letter. Cannot be changed later.")).toBeTruthy();
  });
});
