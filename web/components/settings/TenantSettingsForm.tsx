"use client";

import { useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";
import { can } from "@/lib/tenant";

type View = components["schemas"]["TenantSettingsView"];
const RECORDING_DAYS = [30, 60, 90, 180, 365, 730] as const;

export const floorNotice = (floor: View["retention_floor"]) => {
  const date = new Date(floor.from).toLocaleDateString("en-GB", { dateStyle: "medium", timeZone: "UTC" });
  return `From ${date}, retention cannot be shorter than ${floor.days} days.`;
};

export function TenantSettingsForm({ view }: { view: View }) {
  const { tenantId, role, status } = useTenant();
  const writable = can(role, "settings:write") && status !== "frozen";
  const { settings, retention_floor: floor } = view;
  const [brand, setBrand] = useState(Object.entries(settings.brand ?? {}).map(([locale, name]) => ({ locale, name })));
  const [saved, setSaved] = useState(false);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setSaved(false);
    const text = (key: string) => String(data.get(key) ?? "").trim();
    const reserve = text("default_inbound_reserve_slots");
    const recordings = Number(text("retention.recordings_days"));
    const transcripts = Number(text("retention.transcripts_days"));
    const retentionChanged = recordings !== (settings.retention?.recordings_days ?? 90) || transcripts !== (settings.retention?.transcripts_days ?? 365);
    const { response, error } = await browserApi(tenantId).PATCH("/v1/tenant/settings", {
      body: {
        retention: retentionChanged
          ? {
              recordings_days: recordings as (typeof RECORDING_DAYS)[number],
              transcripts_days: transcripts,
              floor_attestation: settings.retention?.floor_attestation ?? null,
            }
          : null,
        recording_default: text("recording_default") as "on" | "off",
        fallback_e164: text("fallback_e164") || null,
        fallback_locale: text("fallback_locale") || null,
        default_inbound_reserve_slots: reserve === "" ? null : Number(reserve),
        brand: Object.fromEntries(brand.filter((b) => b.locale && b.name).map((b) => [b.locale, b.name])),
      },
    });
    if (!response.ok) return failureOf(response, error);
    setSaved(true);
    return null;
  });
  const err = failure?.fields ?? {};
  return (
    <form ref={form} onSubmit={onSubmit} className="flex max-w-xl flex-col gap-6">
      <FormError innerRef={alert} message={failure?.form} />
      {saved && <Alert tone="ok">Settings saved.</Alert>}
      {!writable && <Alert>You can view these settings but not change them.</Alert>}
      <fieldset disabled={!writable} className="flex flex-col gap-4">
        <legend className="mb-2 text-lg font-semibold">Retention</legend>
        {floor.applies && <p className="text-sm text-muted">{floorNotice(floor)}</p>}
        <Select
          id="retention-recordings"
          name="retention.recordings_days"
          label="Keep recordings for (days)"
          defaultValue={String(settings.retention?.recordings_days ?? 90)}
          error={err["retention.recordings_days"]}
        >
          {RECORDING_DAYS.map((d) => (
            <option key={d} value={d}>
              {d}
            </option>
          ))}
        </Select>
        <Field
          id="retention-transcripts"
          name="retention.transcripts_days"
          type="number"
          min={1}
          label="Keep transcripts for (days)"
          defaultValue={settings.retention?.transcripts_days ?? 365}
          error={err["retention.transcripts_days"]}
        />
      </fieldset>
      <fieldset disabled={!writable} className="flex flex-col gap-4">
        <legend className="mb-2 text-lg font-semibold">Calls</legend>
        <Select id="recording-default" name="recording_default" label="Record calls by default" defaultValue={settings.recording_default ?? "on"} error={err.recording_default}>
          <option value="on">On</option>
          <option value="off">Off</option>
        </Select>
        <Field
          id="fallback-e164"
          name="fallback_e164"
          type="tel"
          label="Fallback number"
          hint="Answers inbound calls when no agent can. International format, for example +9190000000xx."
          defaultValue={settings.fallback_e164 ?? ""}
          error={err.fallback_e164}
        />
        <Field id="fallback-locale" name="fallback_locale" label="Fallback locale" placeholder="en-IN" defaultValue={settings.fallback_locale ?? ""} error={err.fallback_locale} />
        <Field
          id="reserve-slots"
          name="default_inbound_reserve_slots"
          type="number"
          min={0}
          max={20}
          label="Default inbound reserve"
          defaultValue={settings.limits?.inbound_reserve_slots ?? 2}
          hint="Concurrent slots held back for inbound calls."
          error={err.default_inbound_reserve_slots}
        />
      </fieldset>
      <fieldset disabled={!writable} className="flex flex-col gap-3">
        <legend className="mb-2 text-lg font-semibold">Brand name per locale</legend>
        {brand.map((row, i) => (
          <div key={i} className="flex flex-wrap items-end gap-3">
            <Field
              id={`brand-locale-${i}`}
              label="Locale"
              value={row.locale}
              placeholder="en-IN"
              onChange={(e) => setBrand((all) => all.map((b, j) => (j === i ? { ...b, locale: e.target.value } : b)))}
            />
            <Field
              id={`brand-name-${i}`}
              label="Name"
              value={row.name}
              onChange={(e) => setBrand((all) => all.map((b, j) => (j === i ? { ...b, name: e.target.value } : b)))}
            />
            <Button variant="secondary" onClick={() => setBrand((all) => all.filter((_, j) => j !== i))}>
              Remove<span className="sr-only"> brand row {i + 1}</span>
            </Button>
          </div>
        ))}
        {Object.entries(err)
          .filter(([key]) => key.startsWith("brand"))
          .map(([key, msg]) => (
            <p key={key} className="text-sm text-danger">
              {msg}
            </p>
          ))}
        <div>
          <Button variant="secondary" onClick={() => setBrand((all) => [...all, { locale: "", name: "" }])}>
            Add locale
          </Button>
        </div>
      </fieldset>
      {writable && (
        <div>
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : "Save settings"}
          </Button>
        </div>
      )}
    </form>
  );
}
