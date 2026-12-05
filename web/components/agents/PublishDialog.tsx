"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { formErrors, messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { retryMessage } from "@/lib/auth";
import { diffConfigs, type DiffEntry } from "@/lib/diff";
import { can } from "@/lib/tenant";

export type ConfigKind = "persona" | "agent";
export const PLURAL: Record<ConfigKind, string> = { persona: "personas", agent: "agents" };
type PersonaPath<T extends string> = `/v1/personas/{config_id}${T}`;
export const configPath = <T extends string>(kind: ConfigKind, suffix: T) => `/v1/${PLURAL[kind]}/{config_id}${suffix}` as PersonaPath<T>;

export const show = (v: unknown) => (v === undefined ? "" : JSON.stringify(v));

export function DiffList({ entries }: { entries: DiffEntry[] }) {
  if (entries.length === 0) return <p className="text-sm text-muted">No differences.</p>;
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {entries.map((e) => (
        <li key={e.path} className="break-words">
          <span className="font-medium">{e.kind}</span> <code className="font-mono">{e.path || "(root)"}</code>
          {e.kind !== "added" && <> from <code className="font-mono">{show(e.before)}</code></>}
          {e.kind !== "removed" && <> to <code className="font-mono">{show(e.after)}</code></>}
        </li>
      ))}
    </ul>
  );
}

type Props = { kind: ConfigKind; id: string };

export function PublishDialog({ kind, id }: Props) {
  const router = useRouter();
  const { tenantId, role, status } = useTenant();
  const dialog = useRef<HTMLDialogElement>(null);
  const [diff, setDiff] = useState<DiffEntry[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [rejected, setRejected] = useState<Record<string, string>>({});
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState<number | null>(null);
  const ticket = useRef(0);

  if (!can(role, "config:write") || status !== "active") return null;

  async function open() {
    setMessage(null);
    setRejected({});
    setDiff(null);
    setRevision(null);
    const mine = ++ticket.current;
    const el = dialog.current;
    if (el && !el.open) {
      if (el.showModal) el.showModal();
      else el.setAttribute("open", "");
    }
    try {
      const api = browserApi(tenantId);
      const { data: latest } = await api.GET(configPath(kind, "") as "/v1/personas/{config_id}", { params: { path: { config_id: id } } });
      if (!latest) throw new Error("no draft");
      let current: unknown = {};
      if (latest.current_version_id) {
        const { data } = await api.GET(configPath(kind, "/versions/{version_id}") as "/v1/personas/{config_id}/versions/{version_id}", {
          params: { path: { config_id: id, version_id: latest.current_version_id } },
        });
        if (!data) throw new Error("no version");
        current = data.config;
      }
      if (mine === ticket.current) {
        setRevision(latest.revision);
        setDiff(diffConfigs(current, latest.draft_config));
      }
    } catch {
      if (mine === ticket.current) setMessage("Could not load the draft and the current version to compare.");
    }
  }

  function close() {
    const el = dialog.current;
    if (el?.close) el.close();
    else el?.removeAttribute("open");
  }

  async function confirm() {
    if (pending || revision === null) return;
    setPending(true);
    setMessage(null);
    setRejected({});
    try {
      const { response, error } = await browserApi(tenantId).POST(configPath(kind, "/publish"), {
        params: { path: { config_id: id }, header: { "If-Match": String(revision) } },
      });
      if (response.ok) {
        close();
        router.refresh();
      } else if (response.status === 429) setMessage(retryMessage(response));
      else if (response.status === 412) setMessage("The draft changed since you opened this page. Reload to see the latest draft, then publish again.");
      else if (response.status === 422 && (error as ApiErrorBody | undefined)?.code === "publish_rejected") {
        const fields = formErrors(error as ApiErrorBody);
        setRejected(fields);
        setMessage(Object.keys(fields).length ? "The draft cannot be published until these are fixed." : messageOf(error));
      } else setMessage(messageOf(error));
    } catch {
      setMessage(NETWORK_ERROR);
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <Button onClick={open}>Publish…</Button>
      <dialog ref={dialog} aria-labelledby={`publish-${id}-title`} className="m-auto w-full max-w-xl rounded-md border border-edge bg-surface p-6 text-ink backdrop:bg-black/40">
        <h2 id={`publish-${id}-title`} className="text-lg font-semibold">
          Publish this {kind}
        </h2>
        <p className="mt-1 text-sm text-muted">Publishes the saved draft. Changes against the current version:</p>
        <div className="my-4 max-h-80 overflow-auto">
          {diff ? <DiffList entries={diff} /> : !message && <p className="text-sm text-muted">Loading changes…</p>}
        </div>
        <div aria-live="assertive">
          {message && <Alert tone="error">{message}</Alert>}
          {Object.keys(rejected).length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-sm text-danger">
              {Object.entries(rejected).map(([path, msg]) => (
                <li key={path}>
                  <code className="font-mono">{path}</code>: {msg}
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="mt-4 flex justify-end gap-3">
          <Button variant="secondary" onClick={close}>
            Cancel
          </Button>
          <Button onClick={confirm} disabled={pending || diff === null}>
            {pending ? "Publishing…" : "Confirm publish"}
          </Button>
        </div>
      </dialog>
    </>
  );
}
