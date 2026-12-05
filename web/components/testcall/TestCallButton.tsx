"use client";

import { useEffect, useReducer, useRef, useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { VariableRows } from "@/components/preview/VariableRows";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { can } from "@/lib/tenant";
import { failureMessage, reduce, seconds, sessionFailure, type TestCallState } from "@/lib/testcall";
import { rowsToVariables, type VariableRow } from "@/lib/variables";
import type { TestCallSession } from "./session";

const HEARD_DBFS = -50;

/** Calls onHeard once when the track's level first crosses −50 dBFS; returns a stop function. */
function watchLevel(track: MediaStreamTrack, onHeard: () => void): () => void {
  if (typeof AudioContext === "undefined" || typeof MediaStream === "undefined") return () => {};
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 2048;
  ctx.createMediaStreamSource(new MediaStream([track])).connect(analyser);
  void ctx.resume().catch(() => {});
  const buf = new Float32Array(analyser.fftSize);
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    clearInterval(timer);
    void ctx.close().catch(() => {});
  };
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(buf);
    let sum = 0;
    for (const v of buf) sum += v * v;
    if (10 * Math.log10(sum / buf.length || 1e-12) > HEARD_DBFS) {
      stop();
      onHeard();
    }
  }, 100);
  return stop;
}

/** True unless the microphone is already granted, i.e. the browser may show a permission prompt (Ruling 22). */
async function mayPrompt(): Promise<boolean> {
  try {
    return (await navigator.permissions.query({ name: "microphone" as PermissionName })).state !== "granted";
  } catch {
    return true;
  }
}

/** Asks for the microphone before any call is started, so a denied or abandoned prompt never holds a line. */
async function probeMic(): Promise<() => void> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  return () => {
    for (const track of stream.getTracks()) track.stop();
  };
}

function statusText(s: TestCallState): string {
  switch (s.phase) {
    case "starting":
      return "Starting…";
    case "connecting":
      return "Connecting…";
    case "connected": {
      const connected = `Connected in ${seconds(s.connectMs ?? 0)}`;
      return s.heard ? `${connected}. Hearing the agent` : connected;
    }
    case "ended":
      return "Call ended";
    default:
      return "";
  }
}

export function TestCallButton({ agentId, hasPublished, dirty }: { agentId: string; hasPublished: boolean; dirty: boolean }) {
  const { tenantId, role, status } = useTenant();
  const [state, dispatch] = useReducer(reduce, { phase: "idle" });
  const [version, setVersion] = useState<"draft" | "published">("draft");
  const [narrowband, setNarrowband] = useState(true);
  const [rows, setRows] = useState<VariableRow[]>([]);
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const run = useRef(0);
  const busy = useRef(false);
  const session = useRef<TestCallSession | null>(null);
  const abort = useRef<AbortController | null>(null);
  const details = useRef<HTMLDetailsElement>(null);
  const stopMeter = useRef<(() => void) | null>(null);
  const audio = useRef<HTMLAudioElement>(null);
  const startButton = useRef<HTMLButtonElement>(null);
  const endButton = useRef<HTMLButtonElement>(null);
  const live = state.phase === "starting" || state.phase === "connecting" || state.phase === "connected";

  /** Invalidates the current attempt and releases everything it holds: the session (mic tracks, peer connection) and the meter. */
  function teardown() {
    run.current += 1;
    busy.current = false;
    abort.current?.abort();
    abort.current = null;
    stopMeter.current?.();
    stopMeter.current = null;
    const s = session.current;
    session.current = null;
    if (s) void s.end().catch(() => {});
    if (audio.current) audio.current.srcObject = null;
  }

  useEffect(() => teardown, []);

  // The pressed button disables (start) or disappears (end); keep keyboard focus on the control that replaces it.
  const wasLive = useRef(false);
  useEffect(() => {
    if (live === wasLive.current) return;
    wasLive.current = live;
    const lost = document.activeElement === document.body || document.activeElement === null;
    if (live && (lost || document.activeElement === startButton.current)) endButton.current?.focus();
    else if (!live && lost) startButton.current?.focus();
  }, [live]);

  if (!can(role, "calls:test") || status === "frozen") return null;
  const suspended = status === "suspended";

  async function start() {
    if (busy.current || dirty || suspended) return;
    const { variables, errors } = rowsToVariables(rows);
    setRowErrors(errors);
    if (Object.keys(errors).length) {
      if (details.current) details.current.open = true;
      return;
    }
    busy.current = true;
    const attempt = ++run.current;
    const controller = new AbortController();
    abort.current = controller;
    const current = () => run.current === attempt;
    const fail = (message: string) => {
      if (!current()) return;
      teardown();
      dispatch({ type: "failed", message });
    };
    dispatch({ type: "click", at: performance.now() });
    const loading = import("./session");
    loading.catch(() => {});

    try {
      const prompted = await mayPrompt();
      const release = await probeMic();
      release();
      if (!current()) return;
      if (prompted) dispatch({ type: "mic_ready", at: performance.now() });
    } catch (err) {
      return fail(sessionFailure(err));
    }

    let offerUrl: string;
    try {
      const { data, error, response } = await browserApi(tenantId).POST("/v1/test-calls", {
        body: { agent_id: agentId, draft: version === "draft", narrowband, variables },
      });
      if (!data) return fail(failureMessage(response.status, (error as ApiErrorBody | undefined)?.code, messageOf(error)));
      offerUrl = data.offer_url;
    } catch {
      return fail(NETWORK_ERROR);
    }
    if (!current()) return;
    dispatch({ type: "started" });

    try {
      const { openTestCall } = await loading;
      if (!current()) return;
      const opened = await openTestCall({
        offerUrl,
        signal: controller.signal,
        onMicReady: () => {},
        onConnected: () => {
          if (current()) dispatch({ type: "connected", at: performance.now() });
        },
        onBotTrack: (track) => {
          if (!current()) return;
          if (audio.current && typeof MediaStream !== "undefined") {
            audio.current.srcObject = new MediaStream([track]);
            void audio.current.play()?.catch(() => {});
          }
          stopMeter.current?.();
          stopMeter.current = watchLevel(track, () => {
            if (current()) dispatch({ type: "heard" });
          });
        },
        onEnded: () => {
          if (!current()) return;
          teardown();
          dispatch({ type: "ended" });
        },
        onFailed: (err) => fail(sessionFailure(err)),
      });
      if (current()) session.current = opened;
      else void opened.end().catch(() => {});
    } catch (err) {
      fail(sessionFailure(err));
    }
  }

  function hangUp() {
    teardown();
    dispatch({ type: "ended" });
  }

  const describedBy = suspended ? "test-call-suspended" : dirty ? "test-call-dirty" : undefined;
  const text = statusText(state);

  return (
    <section aria-labelledby="test-call-heading" className="flex max-w-3xl flex-col gap-4 rounded-md border border-line bg-surface p-4">
      <h2 id="test-call-heading" className="text-lg font-semibold">
        Browser test call
      </h2>
      <p className="text-sm text-muted">Talk to this agent through your microphone. No phone call is placed and the agent remembers nothing afterwards.</p>
      <div className="flex flex-wrap items-end gap-4">
        <Select id="test-call-version" label="Version" value={version} disabled={live} onChange={(e) => setVersion(e.target.value as "draft" | "published")}>
          <option value="draft">Draft</option>
          {hasPublished && <option value="published">Published</option>}
        </Select>
        <label className="flex min-h-10 items-center gap-2 text-sm font-medium">
          <input type="checkbox" checked={narrowband} disabled={live} onChange={(e) => setNarrowband(e.target.checked)} />
          Phone-line audio (8 kHz)
        </label>
      </div>
      <details ref={details} className="flex flex-col gap-3">
        <summary className="cursor-pointer text-sm font-medium">Call variables</summary>
        <div className="mt-3 flex flex-col gap-3">
          <VariableRows idPrefix="tc" label="Call variable" rows={rows} errors={rowErrors} onChange={setRows} />
        </div>
      </details>
      <div className="flex flex-wrap items-center gap-3">
        <Button key="start" ref={startButton} disabled={dirty || suspended || live} aria-describedby={describedBy} onClick={() => void start()}>
          Test call
        </Button>
        {live && (
          <Button key="end" ref={endButton} variant="danger" onClick={hangUp}>
            End call
          </Button>
        )}
        {suspended && (
          <span id="test-call-suspended" className="text-sm text-muted">
            Test calls are paused while this tenant is suspended
          </span>
        )}
        {dirty && !suspended && !live && (
          <span id="test-call-dirty" className="text-sm text-muted">
            Save the draft to test it
          </span>
        )}
        <p role="status" aria-live="polite" className="text-sm">
          {text}
        </p>
      </div>
      {state.phase === "failed" && state.message && <Alert tone="error">{state.message}</Alert>}
      <audio ref={audio} autoPlay hidden />
    </section>
  );
}
