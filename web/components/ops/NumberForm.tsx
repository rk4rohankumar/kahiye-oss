"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";
import { failureOf, type Failure } from "@/lib/auth";

type NumberView = components["schemas"]["NumberView"];
type Register = components["schemas"]["NumberRegister"];
export type CarrierAccount = components["schemas"]["CarrierAccountView"];
export type AgentOption = { id: string; name: string };

const SERIES: Register["series"][] = ["mobile_10d", "landline_10d", "tollfree", "140", "1600", "1601"];
const PURPOSES: Register["purposes"] = ["service", "transactional", "promotional", "government"];
const RETRYABLE = new Set(["carrier_error", "anchoring_unavailable"]);

function problem(response: Response, error: unknown): Failure {
  const failure = failureOf(response, error);
  return { ...failure, form: failure.form ?? messageOf(error), code: failure.code ?? (error as { code?: string } | undefined)?.code };
}

function slots(data: FormData): number | undefined {
  const raw = String(data.get("slots") ?? "").trim();
  return raw === "" ? undefined : Number(raw);
}

function agentChoice(data: FormData, agents: AgentOption[] | null, current: string | null): { inbound_default_agent_id?: string | null } {
  if (agents === null || !data.has("agent")) return {};
  const chosen = String(data.get("agent") ?? "") || null;
  return chosen === current ? {} : { inbound_default_agent_id: chosen };
}

export function NumberForm({ carriers, agents, number }: { carriers: CarrierAccount[]; agents: AgentOption[] | null; number?: NumberView }) {
  const { tenantId, status } = useTenant();
  const router = useRouter();
  const [notice, setNotice] = useState("");
  const frozen = status === "frozen";
  const key = number?.id ?? "new";
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setNotice("");
    const api = browserApi(tenantId);
    const agent = agentChoice(data, agents, number?.inbound_default_agent_id ?? null);
    if (number) {
      const { response, error } = await api.PATCH("/v1/numbers/{number_id}", {
        params: { path: { number_id: number.id } },
        body: {
          inbound_enabled: data.get("inbound") === "on",
          inbound_reserve_slots: slots(data),
          ...agent,
          paused: data.get("paused") === "on",
        },
      });
      if (!response.ok) return problem(response, error);
      setNotice("Number saved.");
    } else {
      const { response, error } = await api.POST("/v1/numbers", {
        body: {
          carrier_account_id: String(data.get("carrier")),
          e164: String(data.get("e164")).trim(),
          alias: String(data.get("alias") ?? "").trim() || null,
          series: String(data.get("series")) as Register["series"],
          purposes: data.getAll("purposes") as Register["purposes"],
          inbound_reserve_slots: slots(data),
          ...agent,
        },
      });
      if (!response.ok) return problem(response, error);
      (document.getElementById(`number-form-${key}`) as HTMLFormElement | null)?.reset();
      setNotice("Number registered.");
    }
    router.refresh();
    return null;
  });
  const retryable = !number && failure?.code && RETRYABLE.has(failure.code);
  const current = number?.inbound_default_agent_id ?? null;
  const missing = current !== null && agents !== null && !agents.some((a) => a.id === current);

  return (
    <form id={`number-form-${key}`} ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
      <FormError innerRef={alert} message={failure?.form}>
        {retryable && (
          <Button variant="secondary" disabled={pending} onClick={() => form.current?.requestSubmit()}>
            Retry registration
          </Button>
        )}
      </FormError>
      {notice && <Alert tone="ok">{notice}</Alert>}
      {!number && (
        <>
          <Select id={`carrier-${key}`} name="carrier" label="Carrier account" required defaultValue="" disabled={frozen} error={failure?.fields.carrier_account_id}>
            <option value="" disabled>
              Choose an account
            </option>
            {carriers.map((c) => (
              <option key={c.id} value={c.id}>
                {c.provider} {c.auth_id}
              </option>
            ))}
          </Select>
          <Field id={`e164-${key}`} name="e164" label="Phone number" placeholder="+91…" required disabled={frozen} error={failure?.fields.e164} />
          <Field id={`alias-${key}`} name="alias" label="Alias" disabled={frozen} error={failure?.fields.alias} />
          <Select id={`series-${key}`} name="series" label="Series" defaultValue="mobile_10d" disabled={frozen} error={failure?.fields.series}>
            {SERIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </Select>
          <fieldset className="flex flex-col gap-2" disabled={frozen}>
            <legend className="text-sm font-medium">Purposes</legend>
            {PURPOSES.map((p) => (
              <label key={p} className="flex min-h-10 items-center gap-2 text-sm">
                <input type="checkbox" name="purposes" value={p} />
                {p}
              </label>
            ))}
            {failure?.fields.purposes && <p className="text-sm text-danger">{failure.fields.purposes}</p>}
          </fieldset>
        </>
      )}
      <Field
        id={`slots-${key}`}
        name="slots"
        label="Reserve slots"
        type="number"
        min={0}
        inputMode="numeric"
        defaultValue={number?.inbound_reserve_slots}
        disabled={frozen}
        error={failure?.fields.inbound_reserve_slots}
      />
      {agents === null && <Alert tone="error">Could not load agents, so the default agent cannot be changed. Reload to try again.</Alert>}
      <Select id={`agent-${key}`} name="agent" label="Default agent" defaultValue={current ?? ""} disabled={frozen || agents === null} error={failure?.fields.inbound_default_agent_id}>
        <option value="">None</option>
        {missing && <option value={current}>Current agent (not in the list)</option>}
        {(agents ?? []).map((a) => (
          <option key={a.id} value={a.id}>
            {a.name}
          </option>
        ))}
      </Select>
      {number && (
        <>
          <label className="flex min-h-10 items-center gap-2 text-sm">
            <input type="checkbox" name="inbound" defaultChecked={number.inbound_enabled} disabled={frozen} aria-invalid={failure?.fields.inbound_enabled ? true : undefined} />
            Inbound enabled
          </label>
          <label className="flex min-h-10 items-center gap-2 text-sm">
            <input type="checkbox" name="paused" defaultChecked={number.paused_at !== null} disabled={frozen} />
            Paused
          </label>
        </>
      )}
      <Button type="submit" disabled={pending || frozen}>
        {pending ? "Saving…" : number ? "Save number" : "Register number"}
      </Button>
    </form>
  );
}
