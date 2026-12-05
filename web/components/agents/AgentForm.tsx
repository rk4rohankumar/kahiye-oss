"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, type ReactNode } from "react";
import { BuiltinToggles } from "@/components/agents/BuiltinToggles";
import { ConflictNotice, type Conflict } from "@/components/agents/ConflictNotice";
import { FieldsEditor, type FieldDef, type OutcomeDef } from "@/components/agents/FieldsEditor";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { TestCallButton } from "@/components/testcall/TestCallButton";
import { LOCALE, parseLanguages } from "@/components/personas/PersonaForm";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";
import { diffConfigs } from "@/lib/diff";
import { can } from "@/lib/tenant";

type Resource = components["schemas"]["ConfigResource"];
type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
type Persona = { id: string; name: string };
type Goal = { id: string; text: string; required: boolean };
type Variable = { key: string; type: string; default?: string | number | boolean | null; required?: boolean; description?: string };
type Target = { label: string; e164: string; hours?: unknown; urgent?: boolean };

const obj = (v: unknown): Json => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Json) : {});
const list = <T,>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);

const EMPTY: Json = {
  schema_version: 1,
  purpose: "service",
  disclosure_purpose: { "en-IN": "" },
  directions: ["inbound"],
  mode: "simple",
  languages: { default: "en-IN", allowed: ["en-IN"], code_switch: "none" },
  instructions: "",
};

function TextArea({ id, label, value, onChange, hint }: { id: string; label: string; value: string; onChange: (v: string) => void; hint?: string }) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <textarea id={id} rows={5} value={value} onChange={(e) => onChange(e.target.value)} aria-describedby={hint ? `${id}-hint` : undefined} className="rounded-md border border-edge bg-surface px-3 py-2 text-sm" />
      {hint && (
        <p id={`${id}-hint`} className="text-sm text-muted">
          {hint}
        </p>
      )}
    </div>
  );
}

function Section({ title, children, disabled }: { title: string; children: ReactNode; disabled: boolean }) {
  return (
    <fieldset disabled={disabled} className="flex flex-col gap-4 rounded-md border border-line p-4">
      <legend className="px-1 text-lg font-semibold">{title}</legend>
      {children}
    </fieldset>
  );
}

type Props = { personas: Persona[] | null } & ({ mode: "create"; resource?: undefined } | { mode: "edit"; resource: Resource });

export function AgentForm({ mode, resource, personas }: Props) {
  const router = useRouter();
  const { tenantId, slug: tenantSlug, role, status } = useTenant();
  const writable = can(role, "config:write") && status === "active";
  const base = obj(resource?.draft_config);
  const [cfg, setCfg] = useState<Json>(() => (resource ? base : { ...EMPTY, default_persona_id: personas?.[0]?.id }));
  const [langText, setLangText] = useState(() => list<string>(obj(cfg.languages).allowed).join(", "));
  const [numText, setNumText] = useState<Record<string, string>>({});
  const [varText, setVarText] = useState<string[]>(() => list<Variable>(cfg.variables).map((v) => (v.default === undefined || v.default === null ? "" : String(v.default))));
  const [name, setName] = useState(resource?.name ?? "");
  const [agentSlug, setAgentSlug] = useState(resource?.slug ?? "");
  const [revision, setRevision] = useState(resource?.revision ?? 0);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [saved, setSaved] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const alert = useRef<HTMLDivElement>(null);

  const patch = (changes: Json) => setCfg((c) => ({ ...c, ...changes }));
  const patchIn = (key: string, changes: Json) => setCfg((c) => ({ ...c, [key]: { ...obj(c[key]), ...changes } }));
  const languages = obj(cfg.languages);
  const allowed = parseLanguages(langText).filter((l) => LOCALE.test(l));
  const flow = cfg.mode === "flow";
  const builtins = obj(obj(cfg.tools).builtins);
  const goals = list<Goal>(cfg.goals);
  const variables = list<Variable>(cfg.variables);
  const targets = list<Target>(obj(cfg.transfer).targets);
  const directions = list<string>(cfg.directions);

  function toConfig(): Json {
    const disclosure: Record<string, string> = {};
    for (const l of allowed) disclosure[l] = String(obj(cfg.disclosure_purpose)[l] ?? "").trim();
    const def = allowed.includes(languages.default) ? languages.default : (allowed[0] ?? languages.default);
    const out: Json = { ...cfg, disclosure_purpose: disclosure, languages: { ...languages, default: def, allowed } };
    for (const [path, raw] of Object.entries(numText)) {
      const [section, key] = path.split(".") as [string, string];
      const copy: Json = { ...obj(out[section]) };
      if (raw.trim() === "") delete copy[key];
      else copy[key] = Number.isNaN(Number(raw)) ? raw : Number(raw);
      out[section] = copy;
    }
    if (Array.isArray(out.variables))
      out.variables = list<Variable>(out.variables).map((v, i) => {
        if (v.type !== "number") return v;
        const rest = { ...v };
        delete rest.default;
        const raw = (varText[i] ?? "").trim();
        return raw === "" ? rest : { ...rest, default: Number.isNaN(Number(raw)) ? raw : Number(raw) };
      });
    if (cfg.mode === "flow" && !cfg.flow) out.flow = { initial: "start", nodes: { start: { instructions: "" } } };
    return out;
  }

  // The test call runs the stored draft (Ruling 21), so any difference from the last saved config disables it.
  const [savedConfig, setSavedConfig] = useState(() => JSON.stringify(toConfig()));
  const dirty = mode === "edit" && JSON.stringify(toConfig()) !== savedConfig;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (pending || !writable) return;
    setPending(true);
    setSaved(false);
    setMessage(null);
    setErrors({});
    setConflict(null);
    const api = browserApi(tenantId);
    const config = toConfig();
    try {
      if (mode === "create") {
        const { response, data: created, error } = await api.POST("/v1/agents", { body: { name: name.trim(), slug: agentSlug.trim(), config } });
        if (response.ok && created) {
          router.push(`/${tenantSlug}/agents/${created.id}`);
          return;
        }
        const failure = failureOf(response, error, { name: "name", slug: "slug" });
        if (failure.code === "slug_taken") setErrors({ slug: failure.form ?? "That slug is taken." });
        else report(failure);
      } else {
        const { response, data: updated, error } = await api.PUT("/v1/agents/{config_id}/draft", {
          params: { path: { config_id: resource.id }, header: { "If-Match": String(revision) } },
          body: { config },
        });
        if (response.ok && updated) {
          setRevision(updated.revision);
          setSavedConfig(JSON.stringify(config));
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
    setErrors(failure.fields);
    setMessage(failure.form ?? (Object.keys(failure.fields).length ? "Some fields need attention." : null));
  }

  async function loadConflict(mine: Json) {
    setConflict({ phase: "mismatch" });
    if (mode !== "edit") return;
    try {
      const { data } = await browserApi(tenantId).GET("/v1/agents/{config_id}", { params: { path: { config_id: resource.id } } });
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

  const editRow = <T,>(key: string, items: T[], i: number, changes: Partial<T>) => patch({ [key]: items.map((x, j) => (j === i ? { ...x, ...changes } : x)) });
  const dropRow = <T,>(key: string, items: T[], i: number) => {
    if (key === "variables") setVarText((t) => t.filter((_, j) => j !== i));
    patch({ [key]: items.filter((_, j) => j !== i) });
  };
  const numValue = (key: string, current: unknown, fallback: number) => numText[key] ?? String(current ?? fallback);
  const setTargets = (next: Target[]) => patchIn("transfer", { targets: next });

  const form = (
    <form onSubmit={save} className="flex max-w-3xl flex-col gap-6" noValidate>
      <div ref={alert} tabIndex={-1} className="outline-none" aria-live="assertive">
        {message && <Alert tone="error">{message}</Alert>}
        <ConflictNotice conflict={conflict} onAdopt={adoptTheirRevision} />
        {Object.keys(errors).length > 0 && (
          <Alert tone="error">
            <ul className="list-disc pl-5">
              {Object.entries(errors).map(([path, msg]) => (
                <li key={path}>
                  {path}: {msg}
                </li>
              ))}
            </ul>
          </Alert>
        )}
      </div>
      {saved && <Alert tone="ok">Draft saved.</Alert>}
      {!writable && <Alert>{status === "active" ? "You can view this agent but not change it." : "This workspace is read-only."}</Alert>}

      <Section title="Identity" disabled={!writable}>
        {mode === "create" && (
          <>
            <Field id="agent-name" label="Name" error={errors.name} value={name} onChange={(e) => setName(e.target.value)} />
            <Field id="agent-slug" label="Slug" hint="Lowercase letters, numbers and underscores, starting with a letter. Cannot be changed later." error={errors.slug} value={agentSlug} onChange={(e) => setAgentSlug(e.target.value)} />
          </>
        )}
        <Select id="purpose" label="Purpose" value={cfg.purpose ?? "service"} error={errors.purpose} onChange={(e) => patch({ purpose: e.target.value })}>
          {["service", "transactional", "promotional", "government"].map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </Select>
        <fieldset className="flex flex-wrap gap-x-4">
          <legend className="text-sm font-medium">Directions</legend>
          {["inbound", "outbound"].map((d) => (
            <label key={d} className="flex min-h-10 items-center gap-2 text-sm">
              <input type="checkbox" checked={directions.includes(d)} onChange={(e) => patch({ directions: e.target.checked ? [...directions, d] : directions.filter((x) => x !== d) })} />
              {d}
            </label>
          ))}
        </fieldset>
        <Select id="agent-mode" label="Mode" value={cfg.mode} disabled={mode === "edit"} onChange={(e) => patch({ mode: e.target.value })}>
          <option value="simple">Simple (goals)</option>
          <option value="flow">Flow (steps)</option>
        </Select>
        {mode === "edit" && <p className="-mt-2 text-sm text-muted">The mode is fixed after the agent is created.</p>}
        {allowed.map((l) => (
          <Field
            key={l}
            id={`disclosure-${l}`}
            label={`Disclosure purpose (${l})`}
            hint="Said in the opening disclosure, for example: help with your order."
            error={errors[`disclosure_purpose.${l}`]}
            value={String(obj(cfg.disclosure_purpose)[l] ?? "")}
            onChange={(e) => patch({ disclosure_purpose: { ...obj(cfg.disclosure_purpose), [l]: e.target.value } })}
          />
        ))}
        <Select id="default-persona" label="Default persona" value={cfg.default_persona_id ?? ""} error={errors.default_persona_id} onChange={(e) => patch({ default_persona_id: e.target.value })}>
          {!cfg.default_persona_id && <option value="">Choose a persona</option>}
          {(personas ?? []).map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </Select>
        {!personas && <Alert tone="error">Could not load personas.</Alert>}
      </Section>

      <Section title="Language" disabled={!writable}>
        <Field id="allowed-languages" label="Allowed languages" hint="Locale codes separated by commas, for example en-IN, hi-IN." error={errors["languages.allowed"]} value={langText} onChange={(e) => setLangText(e.target.value)} />
        <Select id="default-language" label="Default language" value={allowed.includes(languages.default) ? languages.default : (allowed[0] ?? "")} error={errors["languages.default"]} onChange={(e) => patchIn("languages", { default: e.target.value })}>
          {allowed.map((l) => (
            <option key={l} value={l}>
              {l}
            </option>
          ))}
        </Select>
        <Select id="code-switch" label="Code switching" value={languages.code_switch ?? "none"} onChange={(e) => patchIn("languages", { code_switch: e.target.value })}>
          <option value="none">None</option>
          <option value="hinglish">Hinglish</option>
        </Select>
      </Section>

      <Section title="Instructions" disabled={!writable}>
        <TextArea id="instructions" label="Instructions" value={cfg.instructions ?? ""} onChange={(v) => patch({ instructions: v })} />
        <TextArea id="post-identity-context" label="Context shared after identity is confirmed" value={cfg.post_identity_context ?? ""} onChange={(v) => patch({ post_identity_context: v })} />
        {variables.map((v, i) => (
          <fieldset key={i} className="flex flex-col gap-3 rounded-md border border-line p-4">
            <legend className="px-1 text-sm font-medium">Variable {i + 1}</legend>
            <Field id={`variable-${i}-key`} label={`Variable ${i + 1} key`} error={errors[`variables.${i}.key`]} value={v.key} onChange={(e) => editRow("variables", variables, i, { key: e.target.value })} />
            <Select id={`variable-${i}-type`} label={`Variable ${i + 1} type`} value={v.type} onChange={(e) => { setVarText((t) => Object.assign([...t], { [i]: "" })); editRow("variables", variables, i, { type: e.target.value, default: undefined }); }}>
              {["string", "number", "boolean"].map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </Select>
            {v.type === "boolean" ? (
              <Select
                id={`variable-${i}-default`}
                label={`Variable ${i + 1} default`}
                error={errors[`variables.${i}.default`]}
                value={v.default === undefined || v.default === null ? "" : String(v.default)}
                onChange={(e) => editRow("variables", variables, i, { default: e.target.value === "" ? undefined : e.target.value === "true" })}
              >
                <option value="">No default</option>
                <option value="true">true</option>
                <option value="false">false</option>
              </Select>
            ) : (
              <Field
                id={`variable-${i}-default`}
                label={`Variable ${i + 1} default`}
                inputMode={v.type === "number" ? "decimal" : undefined}
                error={errors[`variables.${i}.default`]}
                value={varText[i] ?? ""}
                onChange={(e) => {
                  const raw = e.target.value;
                  setVarText((t) => Object.assign([...t], { [i]: raw }));
                  if (v.type === "string") editRow("variables", variables, i, { default: raw === "" ? undefined : raw });
                }}
              />
            )}
            <Field id={`variable-${i}-description`} label={`Variable ${i + 1} description`} value={v.description ?? ""} onChange={(e) => editRow("variables", variables, i, { description: e.target.value })} />
            <label className="flex min-h-10 items-center gap-2 text-sm">
              <input type="checkbox" checked={Boolean(v.required)} onChange={(e) => editRow("variables", variables, i, { required: e.target.checked })} />
              Required<span className="sr-only"> for variable {i + 1}</span>
            </label>
            <div>
              <Button variant="secondary" onClick={() => dropRow("variables", variables, i)}>
                Remove variable {i + 1}
              </Button>
            </div>
          </fieldset>
        ))}
        <div>
          <Button variant="secondary" onClick={() => { setVarText((t) => [...t, ""]); patch({ variables: [...variables, { key: "", type: "string" }] }); }}>
            Add variable
          </Button>
        </div>
      </Section>

      <Section title="Conversation" disabled={!writable}>
        {flow ? (
          <p className="text-sm">
            This agent follows a step flow.{" "}
            {mode === "edit" ? (
              <Link href={`/${tenantSlug}/agents/${resource.id}/flow`} className="text-accent underline">
                Edit the flow
              </Link>
            ) : (
              "Save it first, then edit the flow."
            )}
          </p>
        ) : (
          <>
            {goals.map((g, i) => (
              <fieldset key={i} className="flex flex-col gap-3 rounded-md border border-line p-4">
                <legend className="px-1 text-sm font-medium">Goal {i + 1}</legend>
                <Field id={`goal-${i}-id`} label={`Goal ${i + 1} id`} error={errors[`goals.${i}.id`]} value={g.id} onChange={(e) => editRow("goals", goals, i, { id: e.target.value })} />
                <Field id={`goal-${i}-text`} label={`Goal ${i + 1} text`} error={errors[`goals.${i}.text`]} value={g.text} onChange={(e) => editRow("goals", goals, i, { text: e.target.value })} />
                <label className="flex min-h-10 items-center gap-2 text-sm">
                  <input type="checkbox" checked={g.required !== false} onChange={(e) => editRow("goals", goals, i, { required: e.target.checked })} />
                  Required<span className="sr-only"> for goal {i + 1}</span>
                </label>
                <div>
                  <Button variant="secondary" onClick={() => dropRow("goals", goals, i)}>
                    Remove goal {i + 1}
                  </Button>
                </div>
              </fieldset>
            ))}
            <div>
              <Button variant="secondary" onClick={() => patch({ goals: [...goals, { id: "", text: "", required: true }] })}>
                Add goal
              </Button>
            </div>
          </>
        )}
      </Section>

      <Section title="Fields and outcomes" disabled={!writable}>
        <FieldsEditor
          fields={list<FieldDef>(cfg.fields)}
          outcomes={list<OutcomeDef>(cfg.outcomes)}
          errors={errors}
          onFields={(fields) => patch({ fields })}
          onOutcomes={(outcomes) => patch({ outcomes })}
        />
      </Section>

      <Section title="Built-ins" disabled={!writable}>
        <BuiltinToggles
          value={builtins}
          onChange={(key, on) => patchIn("tools", { builtins: { ...builtins, [key]: on } })}
        />
      </Section>

      <Section title="Transfer targets" disabled={!writable}>
        {targets.map((t, i) => (
          <fieldset key={i} className="flex flex-col gap-3 rounded-md border border-line p-4">
            <legend className="px-1 text-sm font-medium">Target {i + 1}</legend>
            <Field id={`target-${i}-label`} label={`Target ${i + 1} label`} error={errors[`transfer.targets.${i}.label`]} value={t.label} onChange={(e) => setTargets(targets.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} />
            <Field id={`target-${i}-e164`} label={`Target ${i + 1} phone number`} hint="International format, for example +9190000000xx." error={errors[`transfer.targets.${i}.e164`]} value={t.e164} onChange={(e) => setTargets(targets.map((x, j) => (j === i ? { ...x, e164: e.target.value } : x)))} />
            <label className="flex min-h-10 items-center gap-2 text-sm">
              <input type="checkbox" checked={Boolean(t.urgent)} onChange={(e) => setTargets(targets.map((x, j) => (j === i ? { ...x, urgent: e.target.checked } : x)))} />
              Urgent<span className="sr-only"> target {i + 1}</span>
            </label>
            <div>
              <Button variant="secondary" onClick={() => setTargets(targets.filter((_, j) => j !== i))}>
                Remove target {i + 1}
              </Button>
            </div>
          </fieldset>
        ))}
        <div>
          <Button variant="secondary" onClick={() => setTargets([...targets, { label: "", e164: "", hours: "24x7" }])}>
            Add transfer target
          </Button>
        </div>
      </Section>

      <Section title="Policies" disabled={!writable}>
        <Select id="recording" label="Recording" value={cfg.recording ?? "tenant_default"} onChange={(e) => patch({ recording: e.target.value })}>
          <option value="tenant_default">Workspace default</option>
          <option value="on">On</option>
          <option value="off">Off</option>
        </Select>
        <Select id="identity-check" label="Identity check" value={obj(cfg.identity).check ?? "none"} onChange={(e) => patchIn("identity", { check: e.target.value })}>
          <option value="none">None</option>
          <option value="name_confirm">Confirm name</option>
        </Select>
        <Select id="identity-denied" label="When identity is denied" value={obj(cfg.identity).on_denied ?? "end_call"} onChange={(e) => patchIn("identity", { on_denied: e.target.value })}>
          <option value="end_call">End the call</option>
          <option value="take_message">Take a message</option>
        </Select>
        <Select id="voicemail" label="Voicemail" value={obj(cfg.voicemail).action ?? "hangup"} onChange={(e) => patchIn("voicemail", { action: e.target.value })}>
          <option value="hangup">Hang up</option>
          <option value="leave_message">Leave a message</option>
        </Select>
        <label className="flex min-h-10 items-center gap-2 text-sm">
          <input type="checkbox" checked={Boolean(obj(cfg.escalation).enabled)} onChange={(e) => patchIn("escalation", { enabled: e.target.checked })} />
          Escalate to a human when the caller asks for urgent help
        </label>
        <label className="flex min-h-10 items-center gap-2 text-sm">
          <input type="checkbox" checked={obj(cfg.escalation).warm_transfer !== false} onChange={(e) => patchIn("escalation", { warm_transfer: e.target.checked })} />
          Warm transfer on escalation
        </label>
      </Section>

      <Section title="Limits" disabled={!writable}>
        {(
          [
            ["max_duration_s", "Maximum call length (seconds)", 600],
            ["silence_probe_s", "Silence probe after (seconds)", 8],
            ["max_probes", "Maximum silence probes", 2],
          ] as const
        ).map(([key, label, fallback]) => (
          <Field key={key} id={`limit-${key}`} inputMode="numeric" label={label} error={errors[`limits.${key}`]} value={numValue(`limits.${key}`, obj(cfg.limits)[key], fallback)} onChange={(e) => setNumText((t) => ({ ...t, [`limits.${key}`]: e.target.value }))} />
        ))}
      </Section>

      <Section title="Engine" disabled={!writable}>
        <Select
          id="llm-model"
          label="Model"
          value={obj(cfg.llm).model ?? "claude-haiku-4-5"}
          error={errors["llm.model"]}
          onChange={(e) => {
            const model = e.target.value;
            const llm: Json = { ...obj(cfg.llm), model };
            if (model === "claude-haiku-4-5") delete llm.effort;
            else delete llm.temperature;
            patch({ llm });
          }}
        >
          <option value="claude-haiku-4-5">Claude Haiku 4.5</option>
          <option value="claude-sonnet-5">Claude Sonnet 5</option>
        </Select>
        <Field id="llm-max-tokens" inputMode="numeric" label="Maximum reply tokens" error={errors["llm.max_tokens"]} value={numValue("llm.max_tokens", obj(cfg.llm).max_tokens, 200)} onChange={(e) => setNumText((t) => ({ ...t, "llm.max_tokens": e.target.value }))} />
      </Section>

      {writable && (
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : mode === "create" ? "Create agent" : "Save draft"}
          </Button>
        </div>
      )}
    </form>
  );
  if (mode !== "edit") return form;
  // Outside the form: Enter in a call-variable field must not submit the draft.
  return (
    <div className="flex flex-col gap-6">
      {form}
      <TestCallButton agentId={resource.id} hasPublished={resource.current_version_id != null} dirty={dirty} />
    </div>
  );
}
