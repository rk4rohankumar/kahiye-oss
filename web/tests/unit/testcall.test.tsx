// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TestCallButton } from "@/components/testcall/TestCallButton";
import { TenantProvider } from "@/components/shell/TenantContext";
import { failureMessage, reduce, seconds, sessionFailure } from "@/lib/testcall";
import { rowsToVariables } from "@/lib/variables";

type Opts = {
  offerUrl: string;
  onConnected(): void;
  onBotTrack(track: MediaStreamTrack): void;
  onEnded(): void;
  onFailed(err: unknown): void;
  onMicReady(): void;
  signal?: AbortSignal;
};

const openTestCall = vi.fn();
vi.mock("@/components/testcall/session", () => ({ openTestCall: (opts: Opts) => openTestCall(opts) }));

let fetchMock: ReturnType<typeof vi.fn>;
let getUserMedia: ReturnType<typeof vi.fn>;
const micTrack = { stop: vi.fn() };
let clock = 0;
const end = vi.fn(async () => {});
const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const TENANT = "0198a000-0000-7000-8000-000000000001";
const AGENT = "0198a000-0000-7000-8000-0000000000aa";
const OFFER = "http://127.0.0.1:8101/webrtc/r1/offer?token=v1.x";
const STARTED = { call_id: "0198a000-0000-7000-8000-0000000000bb", offer_url: OFFER, expires_at: "2026-10-23T10:05:00Z" };

beforeEach(() => {
  clock = 0;
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  micTrack.stop.mockClear();
  getUserMedia = vi.fn(async () => ({ getTracks: () => [micTrack] }));
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia }, configurable: true });
  vi.spyOn(performance, "now").mockImplementation(() => clock);
  openTestCall.mockReset();
  openTestCall.mockResolvedValue({ end });
  end.mockClear();
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/agents/x" }, configurable: true });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const widget = (props: { dirty?: boolean; hasPublished?: boolean } = {}, role: "owner" | "editor" | "viewer" = "editor", status = "active") =>
  render(
    <TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status }}>
      <TestCallButton agentId={AGENT} hasPublished={props.hasPublished ?? false} dirty={props.dirty ?? false} />
    </TenantProvider>,
  );
const sent = async (i = 0) => (await (fetchMock.mock.calls[i]![0] as Request).clone().json()) as Record<string, unknown>;
const opts = (): Opts => openTestCall.mock.calls[0]![0] as Opts;
const startCall = async () => {
  fetchMock.mockResolvedValue(json(201, STARTED));
  widget();
  await userEvent.click(screen.getByRole("button", { name: "Test call" }));
  await vi.waitFor(() => expect(openTestCall).toHaveBeenCalled());
};

describe("test-call widget", () => {
  it("posts draft true and narrowband true by default", async () => {
    await startCall();
    const req = fetchMock.mock.calls[0]![0] as Request;
    expect(new URL(req.url).pathname).toBe("/api/v1/test-calls");
    expect(req.method).toBe("POST");
    expect(req.headers.get("X-Kahiye-Tenant")).toBe(TENANT);
    expect(await sent()).toEqual({ agent_id: AGENT, draft: true, narrowband: true, variables: {} });
    expect(opts().offerUrl).toBe(OFFER);
    expect(screen.getByRole("status").textContent).toBe("Connecting…");
  });

  it("sends narrowband false when phone-line audio is unchecked", async () => {
    fetchMock.mockResolvedValue(json(201, STARTED));
    widget({ hasPublished: true });
    await userEvent.click(screen.getByLabelText("Phone-line audio (8 kHz)"));
    await userEvent.selectOptions(screen.getByLabelText("Version"), "published");
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(await sent()).toMatchObject({ draft: false, narrowband: false });
  });

  it("offers Published only when the agent has a published version", () => {
    widget();
    expect(screen.getByRole("option", { name: "Draft" })).toBeTruthy();
    expect(screen.queryByRole("option", { name: "Published" })).toBeNull();
    expect(document.activeElement).toBe(document.body);
  });

  it("ignores a second click while starting", async () => {
    let resolve!: (r: Response) => void;
    fetchMock.mockReturnValue(new Promise<Response>((r) => (resolve = r)));
    widget();
    const button = screen.getByRole("button", { name: "Test call" });
    await userEvent.dblClick(button);
    await userEvent.click(button);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status").textContent).toBe("Starting…");
    await act(async () => resolve(json(201, STARTED)));
    await vi.waitFor(() => expect(openTestCall).toHaveBeenCalledTimes(1));
  });

  it("shows Connected in 1.2 s measured from the click", async () => {
    await startCall();
    clock = 1200;
    act(() => opts().onConnected());
    expect(screen.getByRole("status").textContent).toBe("Connected in 1.2 s");
    expect(screen.getByRole("button", { name: "End call" })).toBeTruthy();
  });

  it("restarts the clock when the microphone prompt resolves", async () => {
    getUserMedia.mockImplementation(async () => {
      clock = 4000;
      return { getTracks: () => [micTrack] };
    });
    await startCall();
    act(() => opts().onMicReady());
    clock = 5100;
    act(() => opts().onConnected());
    expect(screen.getByRole("status").textContent).toBe("Connected in 1.1 s");
    expect(micTrack.stop).toHaveBeenCalled();
  });

  it("asks for the microphone before starting a call, and a denial starts none", async () => {
    getUserMedia.mockRejectedValue(new DOMException("denied", "NotAllowedError"));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Allow microphone access to test the agent.");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Test call" })).toHaveProperty("disabled", false);
  });

  it("starts no call when End is pressed while the microphone prompt is open", async () => {
    let grant!: (stream: { getTracks: () => (typeof micTrack)[] }) => void;
    getUserMedia.mockReturnValue(new Promise((r) => (grant = r)));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    await userEvent.click(screen.getByRole("button", { name: "End call" }));
    await act(async () => grant({ getTracks: () => [micTrack] }));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(micTrack.stop).toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toBe("Call ended");
  });

  it("shows could-not-connect when the transport fails", async () => {
    await startCall();
    act(() => opts().onFailed(new Error("ice failed")));
    expect(screen.getByRole("alert").textContent).toBe("Could not connect audio. Check your network and try again.");
    expect(end).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Test call" })).toHaveProperty("disabled", false);
  });

  it("maps an expired offer to start-a-new-one", async () => {
    await startCall();
    act(() => opts().onFailed(Object.assign(new Error("WebRTC offer rejected with status 410"), { status: 410 })));
    expect(screen.getByRole("alert").textContent).toBe("This test call expired. Start a new one.");
  });

  it("asks for the microphone when access is denied", async () => {
    fetchMock.mockResolvedValue(json(201, STARTED));
    openTestCall.mockRejectedValue(new DOMException("denied", "NotAllowedError"));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Allow microphone access to test the agent.");
  });

  it("maps 503 capacity to the busy message and re-enables the button", async () => {
    fetchMock.mockResolvedValue(json(503, { code: "capacity", message: "no call capacity is free right now" }, { "Retry-After": "5" }));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "All test lines are busy. Try again in a few seconds.");
    expect(screen.getByRole("button", { name: "Test call" })).toHaveProperty("disabled", false);
    expect(openTestCall).not.toHaveBeenCalled();
  });

  it("shows the api message for a refused call", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "validation_failed", message: "a required call variable is missing" }));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "A required call variable is missing");
  });

  it("shows the api message for a suspended tenant", async () => {
    fetchMock.mockResolvedValue(json(403, { code: "tenant_suspended", message: "this tenant is suspended; calls are not allowed" }));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "This tenant is suspended; calls are not allowed");
  });

  it("aborts a session that is still opening when End call is pressed", async () => {
    openTestCall.mockReturnValue(new Promise(() => {}));
    await startCall();
    expect(opts().signal?.aborted).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "End call" }));
    expect(opts().signal?.aborted).toBe(true);
    expect(screen.getByRole("status").textContent).toBe("Call ended");
  });

  it("shows a network message when the api cannot be reached", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Could not reach the server. Try again.");
    expect(screen.getByRole("button", { name: "Test call" })).toHaveProperty("disabled", false);
  });

  it("is hidden for a viewer and for a frozen tenant", () => {
    widget({}, "viewer");
    expect(screen.queryByRole("button", { name: "Test call" })).toBeNull();
    cleanup();
    widget({}, "owner", "frozen");
    expect(screen.queryByRole("button", { name: "Test call" })).toBeNull();
    cleanup();
    widget({}, "editor", "suspended");
    const button = screen.getByRole("button", { name: "Test call" });
    expect(button).toHaveProperty("disabled", true);
    expect(document.getElementById(button.getAttribute("aria-describedby")!)?.textContent).toBe(
      "Test calls are paused while this tenant is suspended",
    );
  });

  it("shows the api message when a test call is already running or starts are rate limited", async () => {
    fetchMock.mockResolvedValue(json(429, { code: "test_call_limit", message: "you already have a test call running; end it first" }));
    widget();
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "You already have a test call running; end it first");
    fetchMock.mockResolvedValue(json(429, { code: "rate_limited", message: "too many attempts; try again later" }, { "Retry-After": "60" }));
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Too many attempts; try again later"));
  });

  it("is disabled with a save note while the draft is dirty", () => {
    widget({ dirty: true });
    const button = screen.getByRole("button", { name: "Test call" });
    expect(button).toHaveProperty("disabled", true);
    const note = document.getElementById(button.getAttribute("aria-describedby")!.split(" ")[0]!);
    expect(note?.textContent).toBe("Save the draft to test it");
  });

  it("ends the call when End call is pressed", async () => {
    await startCall();
    clock = 900;
    act(() => opts().onConnected());
    await userEvent.click(screen.getByRole("button", { name: "End call" }));
    expect(end).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status").textContent).toBe("Call ended");
    act(() => opts().onEnded());
    expect(screen.getByRole("status").textContent).toBe("Call ended");
  });

  it("keeps keyboard focus on the call controls", async () => {
    fetchMock.mockResolvedValue(json(201, STARTED));
    widget();
    screen.getByRole("button", { name: "Test call" }).focus();
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(openTestCall).toHaveBeenCalled());
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "End call" }));
    await userEvent.keyboard("{Enter}");
    expect(end).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Test call" }));
  });

  it("ends the call on unmount", async () => {
    await startCall();
    act(() => opts().onConnected());
    cleanup();
    expect(end).toHaveBeenCalledTimes(1);
  });

  it("ends a session that opens after unmount", async () => {
    let resolve!: (s: { end: typeof end }) => void;
    openTestCall.mockReturnValue(new Promise((r) => (resolve = r)));
    await startCall();
    cleanup();
    await act(async () => resolve({ end }));
    expect(end).toHaveBeenCalledTimes(1);
  });

  it("reports a reserved variable name without calling the api", async () => {
    widget();
    await userEvent.click(screen.getByText("Call variables"));
    await userEvent.click(screen.getByRole("button", { name: "Add call variable" }));
    await userEvent.type(screen.getByLabelText("Call variable 1 name"), "_secret");
    await userEvent.click(screen.getByText("Call variables"));
    const details = screen.getByText("Call variables").closest("details")!;
    expect(details.open).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    expect(details.open).toBe(true);
    expect(screen.getByText("Names starting with _ are reserved.")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("sends typed call variables", async () => {
    fetchMock.mockResolvedValue(json(201, STARTED));
    widget();
    await userEvent.click(screen.getByText("Call variables"));
    await userEvent.click(screen.getByRole("button", { name: "Add call variable" }));
    await userEvent.type(screen.getByLabelText("Call variable 1 name"), "amount");
    await userEvent.selectOptions(screen.getByLabelText("Call variable 1 type"), "number");
    await userEvent.type(screen.getByLabelText("Call variable 1 value"), "250");
    await userEvent.click(screen.getByRole("button", { name: "Test call" }));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect((await sent()).variables).toEqual({ amount: 250 });
  });
});

describe("test-call state", () => {
  it("ignores click unless idle, ended or failed", () => {
    const s = reduce({ phase: "idle" }, { type: "click", at: 5 });
    expect(s).toEqual({ phase: "starting", t0: 5 });
    expect(reduce(s, { type: "click", at: 9 })).toBe(s);
    expect(reduce({ phase: "failed", message: "x" }, { type: "click", at: 1 })).toEqual({ phase: "starting", t0: 1 });
  });

  it("measures connect time from the last clock start", () => {
    let s = reduce({ phase: "idle" }, { type: "click", at: 0 });
    s = reduce(s, { type: "started" });
    s = reduce(s, { type: "mic_ready", at: 300 });
    s = reduce(s, { type: "connected", at: 1500 });
    expect(s).toMatchObject({ phase: "connected", connectMs: 1200 });
    expect(reduce(s, { type: "heard" }).heard).toBe(true);
    expect(reduce(s, { type: "ended" }).phase).toBe("ended");
  });

  it("does not let a late ended overwrite a failure", () => {
    const failed = reduce({ phase: "connecting", t0: 0 }, { type: "failed", message: "m" });
    expect(reduce(failed, { type: "ended" })).toBe(failed);
  });

  it("maps failures to messages", () => {
    expect(failureMessage(503, "capacity")).toBe("All test lines are busy. Try again in a few seconds.");
    expect(failureMessage(403, "role_insufficient")).toBe("Your role cannot place test calls.");
    expect(failureMessage(422, "validation_failed", "bad vars")).toBe("Bad vars");
    expect(failureMessage(403, "tenant_suspended", "this tenant is suspended; calls are not allowed")).toBe("This tenant is suspended; calls are not allowed");
    expect(failureMessage(410, "offer")).toBe("This test call expired. Start a new one.");
    expect(failureMessage(409, "offer")).toBe("This test call could not start. Start a new one.");
    expect(failureMessage(403, "offer")).toBe("This test call could not start. Start a new one.");
    expect(failureMessage(500, "offer")).toBe("Could not connect audio. Check your network and try again.");
    expect(failureMessage(undefined, "NotAllowedError")).toBe("Allow microphone access to test the agent.");
    expect(failureMessage(undefined)).toBe("Could not connect audio. Check your network and try again.");
    expect(sessionFailure(Object.assign(new Error("x"), { status: 503 }))).toBe("All test lines are busy. Try again in a few seconds.");
    expect(sessionFailure(Object.assign(new Error("x"), { status: 422 }))).toBe("This test call could not start. Start a new one.");
  });

  it("formats seconds", () => {
    expect(seconds(1200)).toBe("1.2 s");
    expect(seconds(0)).toBe("0.0 s");
  });

  it("validates variable rows", () => {
    const { variables, errors } = rowsToVariables([
      { id: "a", name: " n ", kind: "number", value: "4.5" },
      { id: "b", name: "", kind: "string", value: "" },
      { id: "c", name: "n", kind: "string", value: "" },
      { id: "d", name: "_x", kind: "string", value: "" },
      { id: "e", name: "flag", kind: "boolean", value: "true" },
      { id: "f", name: "bad", kind: "number", value: "1e3" },
    ]);
    expect(variables).toEqual({ n: 4.5, flag: true });
    expect(errors).toEqual({ b: "Name is required.", c: "Duplicate name.", d: "Names starting with _ are reserved.", f: "Enter a number." });
  });
});
