"use client";

import { useEffect, useRef, useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { NETWORK_ERROR, useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Select } from "@/components/ui/Select";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";

type View = components["schemas"]["LookupIntegrationView"];
type Report = components["schemas"]["ConformanceReport"];
type AuthType = View["auth_type"];

const TEST_BUDGET_S = 45;
const FIELD_MAP = { "auth.token": "token", "auth.header_name": "header_name", "auth.type": "auth", auth: "auth" };

export function LookupIntegration({ initial }: { initial: View | null }) {
  const { tenantId, status } = useTenant();
  const frozen = status === "frozen";
  const [view, setView] = useState<View | null>(initial && { ...initial, signing_secret: null });
  const [authType, setAuthType] = useState<AuthType>(initial?.auth_type ?? "none");
  const [secret, setSecret] = useState<{ value: string; rotated: boolean } | null>(null);
  const [copyState, setCopyState] = useState("");
  const [saved, setSaved] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [testing, setTesting] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [actionError, setActionError] = useState("");
  const [rotating, setRotating] = useState(false);
  const copyButton = useRef<HTMLButtonElement>(null);
  const token = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (secret) copyButton.current?.focus();
  }, [secret]);
  useEffect(() => {
    if (!testing) return;
    const started = Date.now();
    const timer = setInterval(() => setElapsed(Math.min(TEST_BUDGET_S, Math.floor((Date.now() - started) / 1000))), 1000);
    return () => clearInterval(timer);
  }, [testing]);

  const keepsToken = view !== null && view.auth_type === authType && authType !== "none";
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    setSaved("");
    const text = (key: string) => String(data.get(key) ?? "").trim();
    const auth =
      authType === "none"
        ? { type: authType }
        : { type: authType, header_name: authType === "header" ? text("header_name") || null : null, token: text("token") || null };
    const { data: result, response, error } = await browserApi(tenantId).PUT("/v1/integrations/lookup", { body: { url: text("url"), auth } });
    if (!response.ok || !result) return failureOf(response, error, FIELD_MAP);
    if (result.signing_secret) {
      setSecret({ value: result.signing_secret, rotated: false });
      setCopyState("");
    }
    setView({ ...result, signing_secret: null });
    setReport(null);
    if (token.current) token.current.value = "";
    setSaved(result.enabled ? "Saved." : "Saved. Run Test connection to enable lookups.");
    return null;
  });
  const err = failure?.fields ?? {};

  async function copy() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret.value);
      setCopyState("Copied");
    } catch {
      setCopyState("Could not copy. Select the secret and copy it manually.");
    }
  }

  async function runTest() {
    setElapsed(0);
    setTesting(true);
    setActionError("");
    setReport(null);
    try {
      const { data, response, error } = await browserApi(tenantId).POST("/v1/integrations/lookup/test");
      if (!response.ok || !data) {
        setActionError(messageOf(error));
        return;
      }
      setReport(data);
      // A pass enables; a failure leaves a live integration enabled (only URL or auth changes disable it).
      if (data.passed) setView((v) => v && { ...v, enabled: true, conformance_passed_at: data.checked_at });
    } catch {
      setActionError(NETWORK_ERROR);
    } finally {
      setTesting(false);
    }
  }

  async function rotate() {
    setRotating(true);
    setActionError("");
    try {
      const { data, response, error } = await browserApi(tenantId).POST("/v1/integrations/lookup/signing-secret");
      if (!response.ok || !data?.signing_secret) {
        setActionError(messageOf(error));
        return;
      }
      setSecret({ value: data.signing_secret, rotated: true });
      setCopyState("");
      setReport(null);
    } catch {
      setActionError(NETWORK_ERROR);
    } finally {
      setRotating(false);
    }
  }

  const failed = report ? report.cases.filter((c) => !c.passed).length : 0;
  return (
    <div className="flex flex-col gap-4">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">Status:</span>
        {!view ? <Badge>Not configured</Badge> : view.enabled ? <Badge tone="ok">Enabled</Badge> : <Badge tone="danger">Needs a passing test</Badge>}
      </p>
      {secret && (
        <Alert tone="info">
          <p className="font-medium">Copy this signing secret now. It is shown only once and cannot be retrieved later.</p>
          {secret.rotated && <p className="mt-1">Update your endpoint with the new secret before testing. The previous secret keeps working until the next rotation.</p>}
          <p className="mt-2 break-all rounded border border-line bg-canvas p-2 font-mono text-ink">{secret.value}</p>
          <div className="mt-3 flex gap-2">
            <Button ref={copyButton} variant="secondary" onClick={copy}>
              {copyState === "Copied" ? "Copied" : "Copy secret"}
            </Button>
            <Button variant="secondary" onClick={() => setSecret(null)}>
              Dismiss
            </Button>
          </div>
          <p role="status" className="mt-2 text-sm">
            {copyState}
          </p>
        </Alert>
      )}
      <form ref={form} onSubmit={onSubmit} className="flex max-w-xl flex-col gap-4">
        <FormError innerRef={alert} message={failure?.form} />
        <Field
          id="lookup-url"
          name="url"
          type="url"
          label="Endpoint URL"
          defaultValue={view?.url ?? ""}
          placeholder="https://crm.example.com/kahiye/lookup"
          maxLength={2048}
          required
          disabled={frozen}
          error={err.url}
        />
        <Select id="lookup-auth" label="Authentication" value={authType} onChange={(e) => setAuthType(e.target.value as AuthType)} disabled={frozen} error={err.auth}>
          <option value="none">None (signature only)</option>
          <option value="bearer">Bearer token</option>
          <option value="header">Custom header</option>
        </Select>
        {authType === "header" && (
          <Field
            id="lookup-header"
            name="header_name"
            label="Header name"
            defaultValue={view?.header_name ?? ""}
            maxLength={64}
            pattern="[A-Za-z0-9\-]+"
            required
            disabled={frozen}
            error={err.header_name}
          />
        )}
        {authType !== "none" && (
          <Field
            ref={token}
            id="lookup-token"
            name="token"
            type="password"
            label="Token"
            autoComplete="off"
            hint={keepsToken ? "Leave blank to keep the stored token." : "Stored encrypted; it is never shown again."}
            required={!keepsToken}
            disabled={frozen}
            error={err.token}
          />
        )}
        <p className="text-sm text-muted">Live calls wait up to 1.5 s for inbound lookups and 5 s for outbound ones.</p>
        {!frozen && (
          <div>
            <Button type="submit" disabled={pending}>
              {pending ? "Saving…" : "Save"}
            </Button>
          </div>
        )}
        <p role="status" className="text-sm text-ok">
          {saved}
        </p>
      </form>
      {view && !frozen && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-3">
            <Button variant="secondary" onClick={runTest} disabled={testing}>
              {testing ? "Testing…" : "Test connection"}
            </Button>
            <Button variant="secondary" onClick={rotate} disabled={rotating}>
              {rotating ? "Rotating…" : "Rotate signing secret"}
            </Button>
          </div>
          {testing && (
            <div className="flex flex-col gap-1 text-sm">
              <p role="status">Testing your endpoint. This can take up to {TEST_BUDGET_S} seconds.</p>
              <progress max={TEST_BUDGET_S} value={elapsed} aria-label="Test connection progress" className="w-full max-w-xs accent-accent" />
            </div>
          )}
          <FormError message={actionError} />
          {report && (
            <section aria-labelledby="lookup-results-heading" className="flex flex-col gap-2">
              <h3 id="lookup-results-heading" className="text-base font-semibold">
                Test results
              </h3>
              <p className="text-sm">{failed === 0 ? `All ${report.cases.length} checks passed.` : `${failed} of ${report.cases.length} checks failed.`}</p>
              <ul aria-label="Test results" className="flex flex-col divide-y divide-line rounded-md border border-line bg-surface">
                {report.cases.map((c) => (
                  <li key={c.name} className="flex flex-col gap-1 p-3 text-sm">
                    <p className="flex flex-wrap items-center gap-2">
                      <Badge tone={c.passed ? "ok" : "danger"}>{c.passed ? "Pass" : "Fail"}</Badge>
                      <span className="font-mono">{c.name}</span>
                    </p>
                    <p className="break-words text-muted">{c.detail}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
