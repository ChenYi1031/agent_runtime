import { useMemo } from "react";
import { ReactFlow, Background, Controls, type Edge, type Node } from "reactflow";
import "reactflow/dist/style.css";
import type { StepRow } from "../api";

const STATUS_COLOR: Record<string, string> = {
  PENDING: "#bfbfbf", RUNNING: "#1677ff", SUCCEEDED: "#52c41a",
  FAILED: "#ff4d4f", WAITING_APPROVAL: "#fa8c16",
};

export default function StepGraph({ steps, onSelect }: {
  steps: StepRow[]; onSelect: (s: StepRow) => void;
}) {
  const { nodes, edges } = useMemo(() => {
    const ns: Node[] = steps.map((s, i) => ({
      id: s.step_id,
      position: { x: (i % 4) * 220, y: Math.floor(i / 4) * 130 },
      style: {
        background: "#fff", border: `2px solid ${STATUS_COLOR[s.status] ?? "#d9d9d9"}`,
        borderRadius: 8, width: 190, padding: 6,
      },
      data: { label: (
        <div onClick={() => onSelect(s)} style={{ cursor: "pointer" }}>
          <div style={{ fontWeight: 600, fontSize: 12 }}>{s.step_id} · {s.name}</div>
          <div style={{ fontSize: 11, color: "#888" }}>{s.type}{s.tool ? ` · ${s.tool}` : ""}</div>
          <div style={{ fontSize: 11, color: STATUS_COLOR[s.status] }}>{s.status}</div>
        </div>
      ) },
    }));
    const es: Edge[] = [];
    // 依赖边：按 PRD DAG depends_on（这里按展示顺序近似线性链 + 依赖标注）
    for (let i = 1; i < steps.length; i++) {
      es.push({ id: `e${i}`, source: steps[i - 1].step_id, target: steps[i].step_id,
        animated: steps[i].status === "RUNNING", style: { stroke: "#bbb" } });
    }
    return { nodes: ns, edges: es };
  }, [steps, onSelect]);

  return (
    <div style={{ height: 480 }}>
      <ReactFlow nodes={nodes} edges={edges} fitView nodesDraggable={false} nodesConnectable={false}>
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
