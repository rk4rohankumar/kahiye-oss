import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { openTestCall } from "@/components/testcall/session";

type Callbacks = {
  onTransportStateChanged(state: string): void;
  onTrackStarted(track: { kind: string }, participant?: { local: boolean }): void;
  onDisconnected(): void;
  onBotDisconnected(): void;
  onError(message: unknown): void;
};

const h = vi.hoisted(() => ({
  clients: [] as {
    options: { callbacks: unknown; enableMic: boolean; enableCam: boolean; transport: unknown };
    connect: ReturnType<typeof vi.fn>;
    disconnect: ReturnType<typeof vi.fn>;
    initDevices: ReturnType<typeof vi.fn>;
    setLogLevel: ReturnType<typeof vi.fn>;
    local: { stop: ReturnType<typeof vi.fn> };
    reject: (err: unknown) => void;
  }[],
  transports: [] as unknown[],
}));

vi.mock("@pipecat-ai/client-js", () => ({
  LogLevel: { NONE: 0, ERROR: 1, WARN: 2, INFO: 3, DEBUG: 4 },
  PipecatClient: class {
    options: (typeof h.clients)[number]["options"];
    reject: (err: unknown) => void = () => {};
    local = { stop: vi.fn() };
    connect = vi.fn(() => new Promise((_, reject) => (this.reject = reject)));
    disconnect = vi.fn(async () => {});
    initDevices = vi.fn(async () => {});
    setLogLevel = vi.fn();
    constructor(options: (typeof h.clients)[number]["options"]) {
      this.options = options;
      h.clients.push(this);
    }
    tracks() {
      return { local: { audio: this.local } };
    }
  },
}));
vi.mock("@pipecat-ai/small-webrtc-transport", () => ({
  SmallWebRTCTransport: class {
    constructor(opts: unknown) {
      h.transports.push(opts);
    }
  },
}));

const probeTrack = { stop: vi.fn() };
const getUserMedia = vi.fn();
const handlers = () => ({ onConnected: vi.fn(), onBotTrack: vi.fn(), onEnded: vi.fn(), onFailed: vi.fn(), onMicReady: vi.fn() });
const OFFER = "http://127.0.0.1:8101/webrtc/r1/offer?token=v1.x";
const client = () => h.clients[0]!;
const cb = () => client().options.callbacks as Callbacks;

beforeEach(() => {
  h.clients.length = 0;
  h.transports.length = 0;
  probeTrack.stop.mockClear();
  getUserMedia.mockReset();
  getUserMedia.mockResolvedValue({ getTracks: () => [probeTrack] });
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
});
afterEach(() => vi.unstubAllGlobals());

describe("openTestCall", () => {
  it("configures the client and connects to the offer url after the mic is ready", async () => {
    const on = handlers();
    await openTestCall({ offerUrl: OFFER, ...on });
    expect(h.transports[0]).toEqual({ iceServers: [] });
    expect(client().options).toMatchObject({ enableMic: true, enableCam: false });
    expect(client().setLogLevel).toHaveBeenCalledWith(2);
    expect(probeTrack.stop).toHaveBeenCalled();
    expect(on.onMicReady).toHaveBeenCalledTimes(1);
    expect(client().connect).toHaveBeenCalledWith({ webrtcRequestParams: { endpoint: OFFER } });
  });

  it("attaches a remote audio track that has no participant", async () => {
    const on = handlers();
    await openTestCall({ offerUrl: OFFER, ...on });
    const remote = { kind: "audio" };
    cb().onTrackStarted({ kind: "audio" }, { local: true });
    cb().onTrackStarted({ kind: "video" });
    cb().onTrackStarted(remote);
    expect(on.onBotTrack).toHaveBeenCalledTimes(1);
    expect(on.onBotTrack).toHaveBeenCalledWith(remote);
  });

  it("ends once when the agent disconnects after connect", async () => {
    const on = handlers();
    await openTestCall({ offerUrl: OFFER, ...on });
    cb().onTransportStateChanged("connected");
    expect(on.onConnected).toHaveBeenCalledTimes(1);
    cb().onBotDisconnected();
    cb().onDisconnected();
    cb().onTransportStateChanged("error");
    client().reject(Object.assign(new Error("x"), { status: 404 }));
    await Promise.resolve();
    expect(on.onEnded).toHaveBeenCalledTimes(1);
    expect(on.onFailed).not.toHaveBeenCalled();
  });

  it("ignores disconnects before connect and reports the offer rejection", async () => {
    const on = handlers();
    await openTestCall({ offerUrl: OFFER, ...on });
    cb().onTransportStateChanged("error");
    cb().onDisconnected();
    cb().onBotDisconnected();
    expect(on.onEnded).not.toHaveBeenCalled();
    const err = Object.assign(new Error("WebRTC offer rejected with status 503"), { status: 503 });
    client().reject(err);
    await vi.waitFor(() => expect(on.onFailed).toHaveBeenCalledWith(err));
    client().reject(new Error("again"));
    cb().onError("late");
    await Promise.resolve();
    expect(on.onFailed).toHaveBeenCalledTimes(1);
  });

  it("reports a transport error after connect once", async () => {
    const on = handlers();
    await openTestCall({ offerUrl: OFFER, ...on });
    cb().onTransportStateChanged("connected");
    cb().onTransportStateChanged("error");
    cb().onDisconnected();
    expect(on.onFailed).toHaveBeenCalledTimes(1);
    expect(on.onEnded).not.toHaveBeenCalled();
  });

  it("rethrows a denied microphone and releases the client", async () => {
    getUserMedia.mockRejectedValue(new DOMException("denied", "NotAllowedError"));
    const on = handlers();
    await expect(openTestCall({ offerUrl: OFFER, ...on })).rejects.toHaveProperty("name", "NotAllowedError");
    expect(client().disconnect).toHaveBeenCalled();
    expect(client().initDevices).not.toHaveBeenCalled();
    expect(client().connect).not.toHaveBeenCalled();
    expect(on.onMicReady).not.toHaveBeenCalled();
  });

  it("end() stops local tracks, disconnects and silences callbacks", async () => {
    const on = handlers();
    const session = await openTestCall({ offerUrl: OFFER, ...on });
    cb().onTransportStateChanged("connected");
    await session.end();
    expect(client().local.stop).toHaveBeenCalled();
    expect(client().disconnect).toHaveBeenCalled();
    cb().onBotDisconnected();
    cb().onTransportStateChanged("error");
    expect(on.onEnded).not.toHaveBeenCalled();
    expect(on.onFailed).not.toHaveBeenCalled();
  });

  it("does not connect when cancelled while the mic prompt is open", async () => {
    const controller = new AbortController();
    let grant!: (s: unknown) => void;
    getUserMedia.mockReturnValue(new Promise((r) => (grant = r)));
    const on = handlers();
    const opening = openTestCall({ offerUrl: OFFER, ...on, signal: controller.signal });
    await vi.waitFor(() => expect(getUserMedia).toHaveBeenCalled());
    controller.abort();
    grant({ getTracks: () => [probeTrack] });
    await opening;
    expect(probeTrack.stop).toHaveBeenCalled();
    expect(client().initDevices).not.toHaveBeenCalled();
    expect(client().connect).not.toHaveBeenCalled();
    expect(client().local.stop).toHaveBeenCalled();
    expect(client().disconnect).toHaveBeenCalled();
    expect(on.onMicReady).not.toHaveBeenCalled();
  });

  it("does nothing when cancelled before the modules load", async () => {
    const controller = new AbortController();
    controller.abort();
    await openTestCall({ offerUrl: OFFER, ...handlers(), signal: controller.signal });
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(h.clients).toHaveLength(0);
  });
});
