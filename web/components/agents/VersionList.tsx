"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { configPath, DiffList, type ConfigKind } from "@/components/agents/PublishDialog";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { formErrors, messageOf, type ApiErrorBody } from "@/lib/api/errors";
import { retryMessage } from "@/lib/auth";
import type { components } from "@/lib/api/schema";
import { diffConfigs, type DiffEntry } from "@/lib/diff";
import { can } from "@/lib/tenant";

type Summary = components["schemas"]["VersionSummary"];
function failure(response: Response, error: unknown): string {
  if (response.status === 429) return retryMessage(response);
  const body = error as ApiErrorBody | undefined;
  if (response.status === 422 && body?.code === "publish_rejected") {
    const list = Object.entries(formErrors(body)).map(([path, msg]) => `${path}: ${msg}`);
    return `This version cannot be restored because it no longer passes validation. ${list.join("; ")}`.trim();
  }
  return messageOf(error);
}

type Panel = { id: string; title: string; json?: string; diff?: DiffEntry[] };

export function VersionList({ kind, id, currentVersionId }: { kind: ConfigKind; id: string; currentVersionId: string | null }) {
  const router = useRouter();
  const { tenantId, role, status } = useTenant();
  const writable = can(role, "config:write") && status === "active";
  const [versions, setVersions] = useState<Summary[] | null>(null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const fetchVersions = useCallback(async (): Promise<Summary[] | string> => {
    try {
      const { data, response, error } = await browserApi(tenantId).GET(configPath(kind, "/versions") as "/v1/personas/{config_id}/versions", {
        params: { path: { config_id: id } },
      });
      return data ? [...data].sort((a, b) => b.version_no - a.version_no) : failure(response, error);
    } catch {
      return NETWORK_ERROR;
    }
  }, [kind, id, tenantId]);

  useEffect(() => {
    let live = true;
    void fetchVersions().then((found) => {
      if (!live) return;
      if (typeof found === "string") setMessage(found);
      else setVersions(found);
    });
    return () => {
      live = false;
    };
  }, [fetchVersions, currentVersionId]);

  async function view(version: Summary, compare: boolean) {
    setMessage(null);
    try {
      const api = browserApi(tenantId);
      const found = await api.GET(configPath(kind, "/versions/{version_id}") as "/v1/personas/{config_id}/versions/{version_id}", {
        params: { path: { config_id: id, version_id: version.id } },
      });
      if (!found.data) return setMessage(failure(found.response, found.error));
      if (!compare) return setPanel({ id: version.id, title: `Version ${version.version_no}`, json: JSON.stringify(found.data.config, null, 2) });
      const draft = await api.GET(configPath(kind, "") as "/v1/personas/{config_id}", { params: { path: { config_id: id } } });
      if (!draft.data) return setMessage(failure(draft.response, draft.error));
      setPanel({ id: version.id, title: `Version ${version.version_no} compared with draft`, diff: diffConfigs(found.data.config, draft.data.draft_config) });
    } catch {
      setMessage(NETWORK_ERROR);
    }
  }

  async function rollBack(version: Summary) {
    setMessage(null);
    try {
      const { response, error } = await browserApi(tenantId).POST(configPath(kind, "/rollback") as "/v1/personas/{config_id}/rollback", {
        params: { path: { config_id: id } },
        body: { version_id: version.id },
      });
      if (!response.ok) return setMessage(failure(response, error));
      setConfirming(null);
      router.refresh();
      const found = await fetchVersions();
      if (typeof found !== "string") setVersions(found);
    } catch {
      setMessage(NETWORK_ERROR);
    }
  }

  return (
    <section aria-labelledby={`versions-${id}`} className="flex flex-col gap-3">
      <h2 id={`versions-${id}`} className="text-lg font-semibold">
        Versions
      </h2>
      {message && <Alert tone="error">{message}</Alert>}
      {versions?.length === 0 && <p className="text-sm text-muted">Nothing has been published yet.</p>}
      <ul className="flex flex-col gap-2">
        {versions?.map((v) => (
          <li key={v.id} className="flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface px-4 py-2 text-sm">
            <span className="font-medium">Version {v.version_no}</span>
            {v.id === currentVersionId && <Badge tone="ok">Current</Badge>}
            <span className="text-muted">
              {v.published_by_email ?? "unknown author"}, <time dateTime={v.published_at}>{new Date(v.published_at).toLocaleString("en-GB", { timeZone: "UTC" })} UTC</time>
            </span>
            <span className="ml-auto flex flex-wrap gap-2">
              <Button variant="secondary" onClick={() => view(v, false)}>
                View<span className="sr-only"> version {v.version_no}</span>
              </Button>
              <Button variant="secondary" onClick={() => view(v, true)}>
                Compare with draft<span className="sr-only"> for version {v.version_no}</span>
              </Button>
              {writable && v.id !== currentVersionId &&
                (confirming === v.id ? (
                  <>
                    <Button variant="danger" onClick={() => rollBack(v)}>
                      Confirm roll back to version {v.version_no}
                    </Button>
                    <Button variant="secondary" onClick={() => setConfirming(null)}>
                      Cancel
                    </Button>
                  </>
                ) : (
                  <Button variant="secondary" onClick={() => setConfirming(v.id)}>
                    Roll back<span className="sr-only"> to version {v.version_no}</span>
                  </Button>
                ))}
            </span>
          </li>
        ))}
      </ul>
      {panel && (
        <div className="rounded-md border border-line bg-surface p-4" role="region" aria-label={panel.title}>
          <h3 className="mb-2 font-medium">{panel.title}</h3>
          {panel.json && <pre className="max-h-96 overflow-auto text-xs">{panel.json}</pre>}
          {panel.diff && <DiffList entries={panel.diff} />}
          <Button variant="secondary" className="mt-3" onClick={() => setPanel(null)}>
            Close
          </Button>
        </div>
      )}
    </section>
  );
}
