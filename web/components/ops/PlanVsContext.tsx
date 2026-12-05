type Obj = Record<string, unknown>;
type Message = { role?: unknown; content?: unknown };
type Node = { functions?: ({ name: string } & Obj)[]; task_messages?: Message[] };

const PRE = "overflow-x-auto whitespace-pre-wrap rounded bg-canvas p-2 font-mono text-xs";

function Missing() {
  return <p className="text-sm text-muted">Not recorded for this call.</p>;
}

function textOf(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    const parts = content.map((p) => (p && typeof p === "object" && typeof (p as Obj).text === "string" ? ((p as Obj).text as string) : JSON.stringify(p)));
    return parts.join("\n");
  }
  return JSON.stringify(content ?? null);
}

function Messages({ messages }: { messages: Message[] }) {
  if (messages.length === 0) return <p className="text-sm">No messages.</p>;
  return (
    <ol className="flex flex-col gap-2">
      {messages.map((m, i) => (
        <li key={i} className="flex flex-col gap-1">
          <span className="text-xs text-muted">{String(m.role ?? "")}</span>
          <pre className={PRE}>{textOf(m.content)}</pre>
        </li>
      ))}
    </ol>
  );
}

function Tools({ tools }: { tools: unknown[] }) {
  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-accent underline">Tool schemas</summary>
      <pre className={`mt-2 ${PRE}`}>{JSON.stringify(tools, null, 2)}</pre>
    </details>
  );
}

export function PlanVsContext({ compiled, contextInitial }: { compiled: Obj | null; contextInitial: Obj | null }) {
  const flow = (compiled?.flow ?? null) as { initial_node?: string; role_message?: string; nodes?: Record<string, Node> } | null;
  const initial = flow?.initial_node ? flow.nodes?.[flow.initial_node] : undefined;
  const tools = Array.isArray(contextInitial?.tools) ? (contextInitial.tools as { name?: string }[]) : [];
  const sent = Array.isArray(contextInitial?.messages) ? (contextInitial.messages as Message[]) : [];
  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
      <section aria-labelledby="plan-heading" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-surface p-3">
        <h3 id="plan-heading" className="font-medium">
          Compiled plan
        </h3>
        {flow ? (
          <>
            <pre className={PRE}>{flow.role_message}</pre>
            <p className="text-sm text-muted">Initial node messages</p>
            <Messages messages={initial?.task_messages ?? []} />
            <p className="text-sm text-muted">Nodes</p>
            <ul className="flex flex-col gap-1 text-sm">
              {Object.entries(flow.nodes ?? {}).map(([name, node]) => (
                <li key={name}>
                  <span className="font-mono">{name}</span>
                  {name === flow.initial_node && <span className="text-muted"> (initial)</span>}
                  <span className="text-muted"> — {(node.functions ?? []).map((f) => f.name).join(", ") || "no functions"}</span>
                </li>
              ))}
            </ul>
            <Tools tools={initial?.functions ?? []} />
          </>
        ) : (
          <Missing />
        )}
      </section>
      <section aria-labelledby="ctx-heading" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-surface p-3">
        <h3 id="ctx-heading" className="font-medium">
          Sent to the model
        </h3>
        {contextInitial ? (
          <>
            <pre className={PRE}>{String(contextInitial.system ?? "")}</pre>
            <p className="text-sm text-muted">Messages</p>
            <Messages messages={sent} />
            <p className="text-sm text-muted">Tools</p>
            {tools.length ? (
              <ul className="list-disc pl-5 font-mono text-sm">
                {tools.map((t, i) => (
                  <li key={`${t.name}-${i}`}>{t.name}</li>
                ))}
              </ul>
            ) : (
              <p className="text-sm">None</p>
            )}
            <Tools tools={tools} />
          </>
        ) : (
          <Missing />
        )}
      </section>
    </div>
  );
}
