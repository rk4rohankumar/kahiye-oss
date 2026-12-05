// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishDialog } from "@/components/agents/PublishDialog";
import { PersonaForm } from "@/components/personas/PersonaForm";
import { VoicePicker, type VoiceOption } from "@/components/personas/VoicePicker";
import { TenantProvider } from "@/components/shell/TenantContext";

const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const ID = "0198a000-0000-7000-8000-0000000000aa";
const VOICES: VoiceOption[] = [
  { speaker: "anushka", label: "Anushka", gender: "female", locales: ["en-IN", "hi-IN"] },
  { speaker: "abhilash", label: "Abhilash", gender: "male", locales: ["en-IN"] },
];
const CONFIG = {
  display_name: "Riya",
  tone: "warm",
  address_style: "formal",
  languages: ["en-IN"],
  voice_by_language: { "en-IN": { provider: "sarvam", model: "bulbul:v3", speaker: "anushka", pace: 1 } },
};
const resource = (revision = 3) => ({ id: ID, name: "Riya", slug: "riya", revision, draft_config: CONFIG, current_version_id: null, current_version_no: null });

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/personas" }, configurable: true });
});
afterEach(() => {
  cleanup();
  refresh.mockReset();
  vi.unstubAllGlobals();
});

const inTenant = (ui: React.ReactNode, role: "owner" | "viewer" = "owner", status = "active") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status }}>{ui}</TenantProvider>);
const request = (call: number) => fetchMock.mock.calls[call]![0] as Request;

describe("persona library", () => {
  it("persona form saves with If-Match and shows revision_mismatch without losing edits", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(json(412, { code: "revision_mismatch", message: "stale" }));
    fetchMock.mockResolvedValueOnce(json(200, { ...resource(4), draft_config: { ...CONFIG, tone: "calm" } }));
    inTenant(<PersonaForm mode="edit" resource={resource()} voices={VOICES} />);
    const tone = screen.getByLabelText("Tone");
    await user.clear(tone);
    await user.type(tone, "brisk");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    const sent = request(0);
    expect(sent.method).toBe("PUT");
    expect(sent.headers.get("If-Match")).toBe("3");
    expect(((await sent.clone().json()) as { config: { tone: string } }).config.tone).toBe("brisk");
    expect((await screen.findByText(/Someone else saved a newer version/)).textContent).toContain("Your edits are still in the form");
    expect((screen.getByLabelText("Tone") as HTMLInputElement).value).toBe("brisk");

    expect(await screen.findByText("Their version compared with yours:")).toBeTruthy();
    expect(request(1).method).toBe("GET");
    expect(screen.getByText("tone").closest("li")!.textContent).toContain('"calm"');
    expect(screen.getByText("tone").closest("li")!.textContent).toContain('"brisk"');
    await user.click(screen.getByRole("button", { name: "Keep my edits and overwrite theirs" }));
    await screen.findByText(/Revision updated/);
    fetchMock.mockResolvedValueOnce(json(200, resource(5)));
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    await screen.findByText("Draft saved.");
    expect(request(2).headers.get("If-Match")).toBe("4");
  });

  it("voice picker plays the returned sample and shows 429 politely", async () => {
    const user = userEvent.setup();
    const createObjectURL = vi.fn(() => "blob:sample-1");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    fetchMock.mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "content-type": "audio/wav" } }));
    const onChange = vi.fn();
    inTenant(<VoicePicker locale="en-IN" voices={VOICES} value={{ speaker: "anushka", pace: 1.2 }} onChange={onChange} sampleText="Hello there" />);
    expect(screen.getAllByRole("radio")).toHaveLength(2);
    expect(screen.getByLabelText("Pace")).toHaveProperty("min", "0.5");
    await user.click(screen.getByRole("radio", { name: /Abhilash/ }));
    expect(onChange).toHaveBeenCalledWith({ speaker: "abhilash", pace: 1.2 });
    await user.click(screen.getByRole("button", { name: /Play sample/ }));
    const player = await waitFor(() => {
      const el = document.querySelector("audio");
      expect(el).not.toBeNull();
      return el!;
    });
    expect(player.getAttribute("src")).toBe("blob:sample-1");
    expect(player.hasAttribute("controls")).toBe(true);
    expect(player.hasAttribute("autoplay")).toBe(false);
    expect(request(0).url).toContain("/v1/voices/sample");
    expect(((await request(0).clone().json()) as { voice: { speaker: string; pace: number } }).voice).toMatchObject({ speaker: "anushka", pace: 1.2 });

    fetchMock.mockResolvedValueOnce(json(429, { code: "rate_limited", message: "slow down" }, { "Retry-After": "120" }));
    await user.click(screen.getByRole("button", { name: /Play sample/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("You have requested too many samples. Try again in 2 minutes.");
  });

  it("publish dialog lists the diff and maps publish_rejected errors", async () => {
    const user = userEvent.setup();
    const VERSION = "0198a000-0000-7000-8000-0000000000bb";
    fetchMock.mockResolvedValueOnce(json(200, { ...resource(3), current_version_id: VERSION }));
    fetchMock.mockResolvedValueOnce(json(200, { id: VERSION, version_no: 1, config: { ...CONFIG, tone: "calm" } }));
    fetchMock.mockResolvedValueOnce(
      json(422, {
        code: "publish_rejected",
        message: "the draft cannot be published",
        errors: [{ loc: ["config", "voice_by_language", "en-IN", "speaker"], msg: "voice is not available", type: "unknown_voice" }],
      }),
    );
    inTenant(<PublishDialog kind="persona" id={ID} />);
    await user.click(screen.getByRole("button", { name: "Publish…" }));
    const dialog = await screen.findByRole("dialog");
    expect((await screen.findByText("tone")).textContent).toBe("tone");
    expect(dialog.textContent).toContain('"calm"');
    expect(dialog.textContent).toContain('"warm"');
    await user.click(screen.getByRole("button", { name: "Confirm publish" }));
    expect(await screen.findByText("voice is not available", { exact: false })).toBeTruthy();
    expect(dialog.textContent).toContain("voice_by_language.en-IN.speaker");
    expect(request(2).headers.get("If-Match")).toBe("3");
    expect(refresh).not.toHaveBeenCalled();
  });

  it("publish dialog compares and publishes the latest saved draft, not the props from before a save", async () => {
    const user = userEvent.setup();
    const VERSION = "0198a000-0000-7000-8000-0000000000bb";
    fetchMock.mockResolvedValueOnce(json(200, { ...resource(4), draft_config: { ...CONFIG, tone: "bright" }, current_version_id: VERSION }));
    fetchMock.mockResolvedValueOnce(json(200, { id: VERSION, version_no: 1, config: CONFIG }));
    fetchMock.mockResolvedValueOnce(json(201, { version_id: VERSION, version_no: 2, config_hash: "h", warnings: [] }));
    inTenant(<PublishDialog kind="persona" id={ID} />);
    await user.click(screen.getByRole("button", { name: "Publish…" }));
    const dialog = await screen.findByRole("dialog");
    expect((await screen.findByText("tone")).textContent).toBe("tone");
    expect(dialog.textContent).toContain('"bright"');
    await user.click(screen.getByRole("button", { name: "Confirm publish" }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(request(2).headers.get("If-Match")).toBe("4");
  });

  it("revokes the previous sample URL on replace and on unmount", async () => {
    const user = userEvent.setup();
    let n = 0;
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => `blob:s-${++n}`, revokeObjectURL }));
    fetchMock.mockImplementation(async () => new Response(new Uint8Array([1]), { status: 200 }));
    const view = inTenant(<VoicePicker locale="en-IN" voices={VOICES} value={{ speaker: "anushka" }} onChange={vi.fn()} sampleText="Hi" />);
    await user.click(screen.getByRole("button", { name: /Play sample/ }));
    await waitFor(() => expect(document.querySelector("audio")?.getAttribute("src")).toBe("blob:s-1"));
    await user.click(screen.getByRole("button", { name: /Play sample/ }));
    await waitFor(() => expect(document.querySelector("audio")?.getAttribute("src")).toBe("blob:s-2"));
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:s-1");
    view.unmount();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:s-2");
  });

  it("shows a network message when the sample request rejects", async () => {
    const user = userEvent.setup();
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));
    inTenant(<VoicePicker locale="en-IN" voices={VOICES} value={{ speaker: "anushka" }} onChange={vi.fn()} sampleText="Hi" />);
    await user.click(screen.getByRole("button", { name: /Play sample/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("Could not reach the server. Try again.");
  });

  it("flags a saved speaker that is not offered for the locale and skips the voice query for a partial locale", () => {
    inTenant(<VoicePicker locale="hi-IN" voices={VOICES} value={{ speaker: "abhilash" }} onChange={vi.fn()} sampleText="Hi" />);
    expect(screen.getByRole("radio", { name: "abhilash" })).toHaveProperty("checked", true);
    expect(screen.getByText(/not available for hi-IN/)).toBeTruthy();
    cleanup();
    inTenant(<VoicePicker locale="en-" value={undefined} onChange={vi.fn()} sampleText="Hi" />);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows an error instead of an empty list when voices failed to load", () => {
    inTenant(<VoicePicker locale="en-IN" voices={null} value={undefined} onChange={vi.fn()} sampleText="Hi" />);
    expect(screen.getByRole("alert").textContent).toBe("Could not load the voice list.");
    expect(screen.queryByText(/No voices are available/)).toBeNull();
  });

  it("is read-only for viewers and frozen workspaces", () => {
    inTenant(<PersonaForm mode="edit" resource={resource()} voices={VOICES} />, "viewer");
    expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
    cleanup();
    inTenant(<PublishDialog kind="persona" id={ID} />, "owner", "frozen");
    expect(screen.queryByRole("button", { name: "Publish…" })).toBeNull();
  });
});

describe("slug hint", () => {
  it("describes the server's identifier pattern, not hyphens", () => {
    inTenant(<PersonaForm mode="create" voices={[]} />);
    expect(screen.getByText("Lowercase letters, numbers and underscores, starting with a letter. Cannot be changed later.")).toBeTruthy();
  });
});
