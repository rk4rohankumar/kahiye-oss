"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";

const REFRESH_BEFORE_MS = 30_000;
const MIN_DELAY_MS = 1_000;
const MAX_DELAY_MS = 2 ** 31 - 1;

export function RecordingPlayer({ callId }: { callId: string }) {
  const { tenantId } = useTenant();
  const [url, setUrl] = useState<string | null>(null);
  const [expiresAt, setExpiresAt] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const audio = useRef<HTMLAudioElement>(null);
  const resume = useRef<{ at: number; playing: boolean } | null>(null);
  const busy = useRef(false);

  async function mint() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setError("");
    try {
      const { data, response, error: body } = await browserApi(tenantId).POST("/v1/calls/{call_id}/recording-url", { params: { path: { call_id: callId } } });
      if (!response.ok || !data) setError(messageOf(body));
      else {
        const el = audio.current;
        resume.current = el && el.currentTime > 0 ? { at: el.currentTime, playing: !el.paused } : null;
        setUrl(data.url);
        setExpiresAt(data.expires_at);
        setExpired(false);
      }
    } catch {
      setError(NETWORK_ERROR);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  const refresh = useEffectEvent(() => void mint());

  useEffect(() => {
    if (!expiresAt || expired) return;
    const delay = Math.min(Math.max(new Date(expiresAt).getTime() - Date.now() - REFRESH_BEFORE_MS, MIN_DELAY_MS), MAX_DELAY_MS);
    if (!Number.isFinite(delay)) return;
    const timer = setTimeout(refresh, delay);
    return () => clearTimeout(timer);
  }, [expiresAt, expired]);

  function restore() {
    const el = audio.current;
    const state = resume.current;
    resume.current = null;
    if (!el || !state) return;
    el.currentTime = state.at;
    if (state.playing) void el.play().catch(() => undefined);
  }

  return (
    <div className="flex flex-col gap-2">
      {url && !expired && <audio ref={audio} controls aria-label="Call recording" src={url} onLoadedMetadata={restore} onError={() => setExpired(true)} className="w-full" />}
      {expired && <p className="text-sm text-muted">The recording link has expired or could not be played.</p>}
      {(!url || expired) && (
        <div>
          <Button variant="secondary" disabled={pending} onClick={mint}>
            {url ? "Reload recording" : "Load recording"}
          </Button>
        </div>
      )}
      <p role="alert" className="text-sm text-danger">
        {error}
      </p>
    </div>
  );
}
