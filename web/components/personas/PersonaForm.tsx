"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { VoicePicker, type VoiceOption, type VoiceValue } from "@/components/personas/VoicePicker";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { ConflictNotice, type Conflict } from "@/components/agents/ConflictNotice";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";
import { diffConfigs } from "@/lib/diff";
import { can } from "@/lib/tenant";

type Resource = components["schemas"]["ConfigResource"];
type Json = Record<string, unknown>;
type Honorific = { position: "prefix" | "suffix"; text: string };
export type PersonaValues = {
  name: string;
  slug: string;
  display_name: string;
  tone: string;
  address_style: string;
  languages: string;
  greetings: Record<string, string>;
  honorifics: Record<string, Honorific>;
  voices: Record<string, VoiceValue>;
};

const ADDRESS_STYLES = ["formal", "informal", "first_name", "title_surname"] as const;
const asRecord = (v: unknown): Json => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Json) : {});
export const LOCALE = /^[a-z]{2,3}-[A-Z]{2}$/;
export const parseLanguages = (text: string) => [...new Set(text.split(/[\s,]+/).filter(Boolean))];

export function toValues(config: Json, name = "", slug = ""): PersonaValues {
  const voices: Record<string, VoiceValue> = {};
  for (const [locale, v] of Object.entries(asRecord(config.voice_by_language))) {
    const voice = asRecord(v);
    voices[locale] = { speaker: String(voice.speaker ?? ""), pace: typeof voice.pace === "number" ? voice.pace : null };
  }
  return {
    name,
    slug,
    display_name: String(config.display_name ?? ""),
    tone: String(config.tone ?? ""),
    address_style: String(config.address_style ?? "formal"),
    languages: Array.isArray(config.languages) ? config.languages.join(", ") : "",
    greetings: asRecord(config.greeting_style) as Record<string, string>,
    honorifics: asRecord(config.honorifics) as Record<string, Honorific>,
    voices,
  };
}

export function toConfig(values: PersonaValues, base: Json): Json {
  const languages = parseLanguages(values.languages);
  const baseVoices = asRecord(base.voice_by_language);
  const greeting_style: Record<string, string> = {};
  const honorifics: Record<string, Honorific> = {};
  const voice_by_language: Record<string, Json> = {};
  for (const locale of languages) {
    const greeting = values.greetings?.[locale]?.trim();
    if (greeting) greeting_style[locale] = greeting;
    const honorific = values.honorifics?.[locale];
    if (honorific?.text?.trim()) honorifics[locale] = { position: honorific.position || "prefix", text: honorific.text.trim() };
    const voice = values.voices?.[locale];
    if (voice?.speaker) voice_by_language[locale] = { ...asRecord(baseVoices[locale]), provider: "sarvam", model: "bulbul:v3", speaker: voice.speaker, pace: voice.pace ?? null };
  }
  return { ...base, schema_version: 1, display_name: values.display_name.trim(), tone: values.tone.trim(), address_style: values.address_style, languages, greeting_style, honorifics, voice_by_language };
}

type Props = { voices: VoiceOption[] | null } & ({ mode: "create"; resource?: undefined } | { mode: "edit"; resource: Resource });

export function PersonaForm({ mode, resource, voices }: Props) {
  const router = useRouter();
  const { tenantId, slug: tenantSlug, role, status } = useTenant();
  const writable = can(role, "config:write") && status === "active";
  const base = asRecord(resource?.draft_config);
  const defaults = toValues(resource ? base : { languages: ["en-IN"] }, resource?.name, resource?.slug);
  const { register, handleSubmit, control, setValue } = useForm<PersonaValues>({ defaultValues: defaults });
  const [revision, setRevision] = useState(resource?.revision ?? 0);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [saved, setSaved] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const alert = useRef<HTMLDivElement>(null);

  const values = useWatch({ control }) as PersonaValues;
  const languages = parseLanguages(values.languages ?? "").filter((l) => LOCALE.test(l));

  async function save(data: PersonaValues) {
    if (pending) return;
    setPending(true);
    setSaved(false);
    setMessage(null);
    setFields({});
    setConflict(null);
    const api = browserApi(tenantId);
    const config = toConfig(data, base);
    try {
      if (mode === "create") {
        const { response, data: created, error } = await api.POST("/v1/personas", { body: { name: data.name.trim(), slug: data.slug.trim(), config } });
        if (response.ok && created) {
          router.push(`/${tenantSlug}/personas/${created.id}`);
          return;
        }
        const failure = failureOf(response, error, { name: "name", slug: "slug" });
        if (failure.code === "slug_taken") setFields({ slug: failure.form ?? "That slug is taken." });
        else report(failure);
      } else {
        const { response, data: updated, error } = await api.PUT("/v1/personas/{config_id}/draft", {
          params: { path: { config_id: resource.id }, header: { "If-Match": String(revision) } },
          body: { config },
        });
        if (response.ok && updated) {
          setRevision(updated.revision);
          setSaved(true);
          router.refresh();
        } else if (response.status === 412) await loadConflict(config);
        else report(failureOf(response, error));
      }
    } catch {
      setMessage(NETWORK_ERROR);
    } finally {
      setPending(false);
      alert.current?.focus();
    }
  }

  function report(failure: ReturnType<typeof failureOf>) {
    setFields(failure.fields);
    setMessage(failure.form ?? (Object.keys(failure.fields).length ? "Some fields need attention." : null));
  }

  async function loadConflict(mine: Json) {
    setConflict({ phase: "mismatch" });
    if (mode !== "edit") return;
    try {
      const { data } = await browserApi(tenantId).GET("/v1/personas/{config_id}", { params: { path: { config_id: resource.id } } });
      if (data) setConflict({ phase: "mismatch", theirs: data.revision, diff: diffConfigs(data.draft_config, mine) });
      else setMessage("Could not load the other version to compare.");
    } catch {
      setMessage(NETWORK_ERROR);
    }
  }

  function adoptTheirRevision() {
    if (conflict?.theirs === undefined) return;
    setRevision(conflict.theirs);
    setConflict({ phase: "refreshed" });
  }

  const sample = values.greetings?.[languages[0] ?? ""]?.trim() || values.display_name?.trim() || "Hello, this is a sample of my voice.";

  return (
    <form onSubmit={handleSubmit(save)} className="flex max-w-2xl flex-col gap-6" noValidate>
      <div ref={alert} tabIndex={-1} className="outline-none" aria-live="assertive">
        {message && <Alert tone="error">{message}</Alert>}
        <ConflictNotice conflict={conflict} onAdopt={adoptTheirRevision} />
        {Object.keys(fields).length > 0 && (
          <Alert tone="error">
            <ul className="list-disc pl-5">
              {Object.entries(fields).map(([path, msg]) => (
                <li key={path}>
                  {path}: {msg}
                </li>
              ))}
            </ul>
          </Alert>
        )}
      </div>
      {saved && <Alert tone="ok">Draft saved.</Alert>}
      {!writable && <Alert>{status === "active" ? "You can view this persona but not change it." : "This workspace is read-only."}</Alert>}
      <fieldset disabled={!writable} className="flex flex-col gap-4">
        <legend className="mb-2 text-lg font-semibold">Persona</legend>
        {mode === "create" && (
          <>
            <Field id="persona-name" label="Name" error={fields.name} {...register("name", { required: true })} />
            <Field id="persona-slug" label="Slug" hint="Lowercase letters, numbers and underscores, starting with a letter. Cannot be changed later." error={fields.slug} {...register("slug", { required: true })} />
          </>
        )}
        <Field id="display-name" label="Display name" error={fields.display_name} {...register("display_name")} />
        <Field id="tone" label="Tone" error={fields.tone} {...register("tone")} />
        <Select id="address-style" label="Address style" error={fields.address_style} {...register("address_style")}>
          {ADDRESS_STYLES.map((s) => (
            <option key={s} value={s}>
              {s.replace("_", " ")}
            </option>
          ))}
        </Select>
        <Field id="languages" label="Languages" hint="Locale codes separated by commas, for example en-IN, hi-IN." error={fields.languages} {...register("languages")} />
      </fieldset>
      {languages.map((locale) => (
        <fieldset key={locale} disabled={!writable} className="flex flex-col gap-4 rounded-md border border-line p-4">
          <legend className="px-1 text-lg font-semibold">{locale}</legend>
          <Field id={`greeting-${locale}`} label={`Greeting (${locale})`} error={fields[`greeting_style.${locale}`]} {...register(`greetings.${locale}`)} />
          <div className="flex flex-wrap items-end gap-3">
            <Select id={`honorific-position-${locale}`} label={`Honorific position (${locale})`} {...register(`honorifics.${locale}.position`)}>
              <option value="prefix">Prefix</option>
              <option value="suffix">Suffix</option>
            </Select>
            <Field id={`honorific-text-${locale}`} label={`Honorific (${locale})`} error={fields[`honorifics.${locale}.text`]} {...register(`honorifics.${locale}.text`)} />
          </div>
          <VoicePicker
            locale={locale}
            voices={voices}
            sampleText={sample}
            value={values.voices?.[locale]}
            error={fields[`voice_by_language.${locale}`] ?? fields[`voice_by_language.${locale}.speaker`]}
            onChange={(v) => setValue(`voices.${locale}`, v, { shouldDirty: true })}
          />
        </fieldset>
      ))}
      {writable && (
        <div>
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : mode === "create" ? "Create persona" : "Save draft"}
          </Button>
        </div>
      )}
    </form>
  );
}
