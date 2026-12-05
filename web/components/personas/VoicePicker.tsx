"use client";

import { useEffect, useRef, useState } from "react";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

export type VoiceOption = components["schemas"]["VoiceOption"];
export type VoiceValue = { speaker: string; pace?: number | null };

type Props = {
  locale: string;
  value: VoiceValue | undefined;
  onChange: (value: VoiceValue) => void;
  sampleText: string;
  voices?: VoiceOption[] | null;
  error?: string;
};

export function sampleRetryMessage(response: Response): string {
  const seconds = Number.parseInt(response.headers.get("Retry-After") ?? "", 10);
  const minutes = Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds / 60) : 1;
  return `You have requested too many samples. Try again in ${minutes} ${minutes === 1 ? "minute" : "minutes"}.`;
}

export function VoicePicker({ locale, value, onChange, sampleText, voices: given, error }: Props) {
  const { tenantId } = useTenant();
  const [fetched, setFetched] = useState<VoiceOption[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [audio, setAudio] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const url = useRef<string | null>(null);

  useEffect(() => {
    if (given !== undefined || !/^[a-z]{2,3}-[A-Z]{2}$/.test(locale)) return;
    let live = true;
    browserApi(tenantId)
      .GET("/v1/voices")
      .then(({ data }) => {
        if (!live) return;
        if (data) setFetched(data);
        else setLoadFailed(true);
      })
      .catch(() => live && setLoadFailed(true));
    return () => {
      live = false;
    };
  }, [given, locale, tenantId]);

  useEffect(
    () => () => {
      if (url.current) URL.revokeObjectURL(url.current);
    },
    [],
  );

  const failed = given === null || loadFailed;
  const options = (given ?? fetched ?? []).filter((v) => v.locales.includes(locale));
  const orphan = value?.speaker && !failed && (given ?? fetched) && !options.some((v) => v.speaker === value.speaker) ? value.speaker : null;
  const id = `voice-${locale}`;

  async function play() {
    if (!value?.speaker || busy) return;
    setBusy(true);
    setProblem(null);
    try {
      const { response, data, error: body } = await browserApi(tenantId).POST("/v1/voices/sample", {
        body: {
          locale,
          text: sampleText,
          voice: { provider: "sarvam", model: "bulbul:v3", speaker: value.speaker, pace: value.pace ?? null },
        },
        parseAs: "blob",
      });
      if (response.status === 429) setProblem(sampleRetryMessage(response));
      else if (!response.ok) setProblem(messageOf(body));
      else {
        if (url.current) URL.revokeObjectURL(url.current);
        url.current = URL.createObjectURL(data as Blob);
        setAudio(url.current);
      }
    } catch {
      setProblem(NETWORK_ERROR);
    } finally {
      setBusy(false);
    }
  }

  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="text-sm font-medium">Voice for {locale}</legend>
      {failed && <Alert tone="error">Could not load the voice list.</Alert>}
      {!failed && options.length === 0 && (given || fetched) && <p className="text-sm text-muted">No voices are available for {locale}.</p>}
      <div role="radiogroup" aria-label={`Voices for ${locale}`} className="flex flex-wrap gap-2">
        {options.map((v) => (
          <label key={v.speaker} className="flex min-h-10 cursor-pointer items-center gap-2 rounded-md border border-edge bg-surface px-3 text-sm has-[:checked]:border-accent has-[:checked]:text-accent">
            <input type="radio" name={id} value={v.speaker} checked={value?.speaker === v.speaker} onChange={() => onChange({ speaker: v.speaker, pace: value?.pace ?? null })} />
            {v.label} <span className="text-muted">({v.gender})</span>
          </label>
        ))}
        {orphan && (
          <label className="flex min-h-10 items-center gap-2 rounded-md border border-danger bg-surface px-3 text-sm">
            <input type="radio" name={id} value={orphan} checked readOnly />
            {orphan}
          </label>
        )}
      </div>
      {orphan && <p className="text-sm text-danger">The saved voice &ldquo;{orphan}&rdquo; is not available for {locale}. Choose another before publishing.</p>}
      {error && <p className="text-sm text-danger">{error}</p>}
      <div className="flex items-center gap-3">
        <label htmlFor={`${id}-pace`} className="text-sm font-medium">
          Pace
        </label>
        <input
          id={`${id}-pace`}
          type="range"
          min={0.5}
          max={2}
          step={0.1}
          value={value?.pace ?? 1}
          disabled={!value?.speaker}
          onChange={(e) => value && onChange({ ...value, pace: Number(e.target.value) })}
        />
        <output htmlFor={`${id}-pace`} className="text-sm tabular-nums">
          {(value?.pace ?? 1).toFixed(1)}x
        </output>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="secondary" onClick={play} disabled={!value?.speaker || busy}>
          {busy ? "Generating…" : "Play sample"}
          <span className="sr-only"> for {locale}</span>
        </Button>
        {audio && <audio controls src={audio} aria-label={`Voice sample for ${locale}`} />}
      </div>
      {problem && <Alert tone="error">{problem}</Alert>}
    </fieldset>
  );
}
