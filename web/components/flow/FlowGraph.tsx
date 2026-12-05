"use client";

import { Background, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { AgentFlow } from "@/lib/flow";
import { flowToGraph } from "@/lib/flow";

export default function FlowGraph({ flow }: { flow: AgentFlow }) {
  const graph = flowToGraph(flow);
  const nodes: Node[] = graph.nodes.map((n) => ({
    id: n.id,
    position: n.position,
    data: { label: n.initial ? `${n.label} (start)` : n.label },
    style: { border: n.initial ? "2px solid var(--color-accent)" : "1px solid var(--color-edge)", borderStyle: n.platform ? "dashed" : "solid", background: "var(--color-surface)", color: "var(--color-ink)", fontSize: 14 },
  }));
  const edges: Edge[] = graph.edges.map((e) => ({ ...e, markerEnd: { type: MarkerType.ArrowClosed }, labelStyle: { fontSize: 12 } }));
  return (
    <div className="h-80 rounded-md border border-line" aria-hidden="true" inert>
      <ReactFlow nodes={nodes} edges={edges} nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} edgesFocusable={false} elementsSelectable={false} panOnDrag={false} zoomOnScroll={false} fitView proOptions={{ hideAttribution: true }}>
        <Background />
      </ReactFlow>
    </div>
  );
}
