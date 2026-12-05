"use client";

import { useEffect, useRef, useState } from "react";
import { FormError } from "@/components/auth/FormError";
import { NETWORK_ERROR, useSubmit } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { failureOf } from "@/lib/auth";
import { can } from "@/lib/tenant";

type Key = components["schemas"]["ApiKeyView"];
const SCOPES = [
  { value: "read", label: "read: calls, config and audit" },
  { value: "config:write", label: "config:write: edit agents and personas" },
  { value: "calls:write", label: "calls:write: place calls" },
];

export function ApiKeyPanel({ initial }: { initial: Key[] }) {
  const { tenantId, role, status } = useTenant();
  const writable = can(role, "api_keys:write") && status !== "frozen";
  const [keys, setKeys] = useState(initial);
  const [secret, setSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [message, setMessage] = useState("");
  const [copyState, setCopyState] = useState("");
  const copyButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (secret) copyButton.current?.focus();
  }, [secret]);
  const { failure, pending, form, alert, onSubmit } = useSubmit(async (data) => {
    const scopes = data.getAll("scopes").map(String);
    const { data: created, response, error } = await browserApi(tenantId).POST("/v1/api-keys", {
      body: { name: String(data.get("name")).trim(), scopes },
    });
    if (!response.ok || !created) return failureOf(response, error);
    setSecret(created.secret);
    setCopied(false);
    setCopyState("");
    setKeys((all) => [created.key, ...all]);
    (document.getElementById("api-key-form") as HTMLFormElement | null)?.reset();
    return null;
  });

  async function copy() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
      setCopyState("Copied");
    } catch {
      setCopied(false);
      setCopyState("Could not copy. Select the key and copy it manually.");
    }
  }

  async function revoke(key: Key) {
    try {
      const { response } = await browserApi(tenantId).DELETE("/v1/api-keys/{key_id}", { params: { path: { key_id: key.id } } });
      if (!response.ok) {
        setMessage("Could not revoke that key. Try again.");
        return;
      }
    } catch {
      setMessage(NETWORK_ERROR);
      return;
    }
    setKeys((all) => all.map((k) => (k.id === key.id ? { ...k, revoked_at: new Date().toISOString() } : k)));
    setMessage(`Key ${key.prefix} revoked.`);
  }

  return (
    <div className="flex flex-col gap-4">
      {secret && (
        <Alert tone="info">
          <p className="font-medium">Copy this key now. It is shown only once and cannot be retrieved later.</p>
          <p className="mt-2 break-all rounded border border-line bg-canvas p-2 font-mono text-ink" data-testid="api-key-secret">
            {secret}
          </p>
          <div className="mt-3 flex gap-2">
            <Button ref={copyButton} variant="secondary" onClick={copy}>
              {copied ? "Copied" : "Copy key"}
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
      {writable && (
        <form id="api-key-form" ref={form} onSubmit={onSubmit} className="flex max-w-md flex-col gap-4">
          <FormError innerRef={alert} message={failure?.form} />
          <Field id="key-name" name="name" label="Key name" maxLength={100} required error={failure?.fields.name} />
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium">Scopes</legend>
            {SCOPES.map((s, i) => (
              <label key={s.value} className="flex items-center gap-2 text-sm">
                <input type="checkbox" name="scopes" value={s.value} defaultChecked={i === 0} />
                {s.label}
              </label>
            ))}
            {failure?.fields.scopes && <p className="text-sm text-danger">{failure.fields.scopes}</p>}
          </fieldset>
          <Button type="submit" disabled={pending}>
            {pending ? "Creating…" : "Create key"}
          </Button>
        </form>
      )}
      {keys.length === 0 ? (
        <p className="text-sm text-muted">No API keys yet.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-line rounded-md border border-line bg-surface">
          {keys.map((k) => (
            <li key={k.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
              <div className="min-w-0 text-sm">
                <p className="font-medium">
                  {k.name} <span className="font-mono text-muted">{k.prefix}</span> {k.revoked_at && <Badge tone="danger">Revoked</Badge>}
                </p>
                <p className="text-muted">Scopes: {k.scopes.join(", ")}</p>
              </div>
              {writable && !k.revoked_at && (
                <Button variant="danger" onClick={() => revoke(k)}>
                  Revoke<span className="sr-only"> {k.name}</span>
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <p role="status" className="text-sm text-muted">
        {message}
      </p>
    </div>
  );
}
