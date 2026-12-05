export type Phase = "idle" | "starting" | "connecting" | "connected" | "ended" | "failed";
export type TestCallState = { phase: Phase; t0?: number; connectMs?: number; heard?: boolean; message?: string };
export type TestCallEvent =
  | { type: "click"; at: number }
  | { type: "mic_ready"; at: number }
  | { type: "started" }
  | { type: "connected"; at: number }
  | { type: "heard" }
  | { type: "ended" }
  | { type: "failed"; message: string };

const LIVE: readonly Phase[] = ["starting", "connecting", "connected"];
const PENDING: readonly Phase[] = ["starting", "connecting"];

export function reduce(s: TestCallState, e: TestCallEvent): TestCallState {
  switch (e.type) {
    case "click":
      return s.phase === "idle" || s.phase === "ended" || s.phase === "failed" ? { phase: "starting", t0: e.at } : s;
    case "mic_ready":
      return PENDING.includes(s.phase) ? { ...s, t0: e.at } : s;
    case "started":
      return s.phase === "starting" ? { ...s, phase: "connecting" } : s;
    case "connected":
      return PENDING.includes(s.phase) ? { ...s, phase: "connected", connectMs: e.at - (s.t0 ?? e.at) } : s;
    case "heard":
      return s.phase === "connected" ? { ...s, heard: true } : s;
    case "ended":
      return LIVE.includes(s.phase) ? { ...s, phase: "ended" } : s;
    case "failed":
      return LIVE.includes(s.phase) ? { ...s, phase: "failed", message: e.message } : s;
  }
}

const BUSY = "All test lines are busy. Try again in a few seconds.";
const EXPIRED = "This test call expired. Start a new one.";
const NOT_STARTED = "This test call could not start. Start a new one.";
const NO_AUDIO = "Could not connect audio. Check your network and try again.";

const sentence = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

/** `code` is the api error code, a DOMException name for microphone errors, or "offer" for an engine offer refusal. */
export function failureMessage(status: number | undefined, code?: string, message?: string): string {
  if (code === "NotAllowedError" || code === "SecurityError") return "Allow microphone access to test the agent.";
  if (code === "NotFoundError") return "Connect a microphone to test the agent.";
  if (status === 503) return BUSY;
  if (status === 403 && code === "role_insufficient") return "Your role cannot place test calls.";
  if (code === "offer") {
    if (status === 410) return EXPIRED;
    return status !== undefined && status >= 400 && status < 500 ? NOT_STARTED : NO_AUDIO;
  }
  if (status === undefined || !message) return NO_AUDIO;
  return sentence(message);
}

/** Maps an error thrown or reported by the browser session (microphone, offer, transport) to a message. */
export function sessionFailure(err: unknown): string {
  const { name, status } = (typeof err === "object" && err !== null ? err : {}) as { name?: unknown; status?: unknown };
  if (typeof name === "string" && /^(NotAllowed|Security|NotFound)Error$/.test(name)) return failureMessage(undefined, name);
  return typeof status === "number" ? failureMessage(status, "offer") : failureMessage(undefined);
}

export const seconds = (ms: number): string => `${(ms / 1000).toFixed(1)} s`;
