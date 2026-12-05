"use client";

import { useState } from "react";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { EventTimeline } from "@/components/ops/EventTimeline";
import { PlanVsContext } from "@/components/ops/PlanVsContext";
import { RecordingPlayer } from "@/components/ops/RecordingPlayer";
import { TranscriptView } from "@/components/ops/TranscriptView";
import { useTenant } from "@/components/shell/TenantContext";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import { messageOf } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";
import { can } from "@/lib/tenant";

type Sensitive = components["schemas"]["CallSensitive"];

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

const PRE = "overflow-x-auto rounded border border-line bg-surface p-3 font-mono text-xs";

export function SensitivePanel({ callId, recordingStatus }: { callId: string; recordingStatus: string }) {
  const { tenantId, role } = useTenant();
  const [data, setData] = useState<Sensitive | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  if (!can(role, "calls:sensitive")) {
    return <Alert tone="info">Transcripts, recordings and debug data are not permitted for your role.</Alert>;
  }

  async function load() {
    if (pending) return;
    setPending(true);
    setError("");
    try {
      const { data: body, response, error: failure } = await browserApi(tenantId).GET("/v1/calls/{call_id}/sensitive", { params: { path: { call_id: callId } } });
      if (!response.ok || !body) setError(messageOf(failure));
      else setData(body);
    } catch {
      setError(NETWORK_ERROR);
    } finally {
      setPending(false);
    }
  }

  const context = data?.events.find((e) => e.type === "llm.context_initial")?.payload ?? null;
  return (
    <>
      <Section title="Recording">
        {recordingStatus === "uploaded" ? <RecordingPlayer callId={callId} /> : <p className="text-sm text-muted">No recording available (status: {recordingStatus}).</p>}
      </Section>
      {!data && (
        <div className="flex flex-col gap-2">
          <div>
            <Button disabled={pending} onClick={load}>
              {pending ? "Loading…" : "Show transcript and debug data"}
            </Button>
          </div>
          {error && <Alert tone="error">{error}</Alert>}
        </div>
      )}
      {data && (
        <>
          <Section title="Transcript">
            <TranscriptView turns={data.turns} />
          </Section>
          <Section title="Plan and model context">
            <PlanVsContext compiled={data.compiled} contextInitial={context} />
          </Section>
          <Section title="Routing trace">{data.routing_trace ? <pre className={PRE}>{JSON.stringify(data.routing_trace, null, 2)}</pre> : <p className="text-sm text-muted">No routing trace.</p>}</Section>
          <Section title="Extracted fields">
            {Object.keys(data.fields).length ? <pre className={PRE}>{JSON.stringify(data.fields, null, 2)}</pre> : <p className="text-sm text-muted">No fields were extracted.</p>}
          </Section>
          <Section title="Events">
            <EventTimeline events={data.events} />
          </Section>
        </>
      )}
    </>
  );
}
