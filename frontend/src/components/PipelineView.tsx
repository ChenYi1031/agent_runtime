import { useMemo } from "react";
import { Card, Col, Row, Statistic, Tag } from "antd";
import type { StepRow, TraceEventRow } from "../api";

interface StageStat {
  key: string; title: string; color: string;
  calls: number; errors: number; retries: number; fallbacks: number;
  detail: string[];
}

const STAGE_DEFS = [
  { key: "model_gateway", title: "模型网关", color: "#722ed1" },
  { key: "harness", title: "Harness 编排", color: "#1677ff" },
  { key: "tool_gateway", title: "工具网关", color: "#13c2c2" },
  { key: "mcp_servers", title: "MCP Server", color: "#52c41a" },
  { key: "data_layer", title: "数据层", color: "#fa8c16" },
];

export default function PipelineView({ steps, events }: { steps: StepRow[]; events: TraceEventRow[] }) {
  const stats = useMemo<StageStat[]>(() => {
    const s: Record<string, StageStat> = {};
    for (const d of STAGE_DEFS) {
      s[d.key] = { ...d, calls: 0, errors: 0, retries: 0, fallbacks: 0, detail: [] };
    }
    for (const st of steps) {
      if (st.type === "llm_generate") {
        s.model_gateway.calls += 1;
        const out = st.output ?? {};
        if (out.model_fallback) { s.model_gateway.fallbacks += 1; }
        if (st.error_code) { s.model_gateway.errors += 1; }
        s.model_gateway.detail.push(`${st.step_id}: ${st.status}${out.parse_level ? ` (${out.parse_level})` : ""}`);
      }
      if (st.tool) {
        s.tool_gateway.calls += 1;
        if (st.error_code) { s.tool_gateway.errors += 1; }
        if (st.status === "SUCCEEDED") {
          s.mcp_servers.calls += 1;
          s.mcp_servers.detail.push(`${st.step_id}: ${st.tool}`);
        } else {
          s.mcp_servers.detail.push(`${st.step_id}: ${st.tool} ✗ ${st.error_code ?? ""}`);
        }
      }
      if (st.type === "memory_write" || st.type === "memory_read") {
        s.data_layer.calls += 1;
        s.data_layer.detail.push(`${st.step_id}: ${st.type}`);
      }
      if (st.status === "FAILED" && st.error_code === "FORBIDDEN_TOOL") {
        s.tool_gateway.retries += 0;
        s.tool_gateway.detail.push(`${st.step_id}: ACL deny (fail-closed)`);
      }
    }
    s.harness.calls = steps.length;
    s.harness.detail.push(`计划步骤 ${steps.length} · checkpoint ${events.filter((e) => e.type === "checkpoint_saved").length} 次`);
    return STAGE_DEFS.map((d) => s[d.key]);
  }, [steps, events]);

  return (
    <Row gutter={[16, 16]} style={{ padding: 8 }}>
      {stats.map((st, i) => (
        <Col key={st.key} xs={24} md={12} xl={8} lg={8}>
          <Card size="small" title={
            <span>
              <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 5,
                background: st.color, marginRight: 8 }} />
              {st.title}
            </span>
          } extra={i < stats.length - 1 ? <Tag style={{ color: "#999" }}>→</Tag> : null}>
            <Row gutter={8}>
              <Col span={8}><Statistic title="调用" value={st.calls} /></Col>
              <Col span={8}><Statistic title="错误" value={st.errors}
                valueStyle={{ color: st.errors ? "#ff4d4f" : undefined }} /></Col>
              <Col span={8}><Statistic title="降级" value={st.fallbacks}
                valueStyle={{ color: st.fallbacks ? "#fa8c16" : undefined }} /></Col>
            </Row>
            <div style={{ marginTop: 8, fontSize: 11, color: "#888", maxHeight: 90, overflow: "auto" }}>
              {st.detail.map((d, j) => <div key={j}>{d}</div>)}
            </div>
          </Card>
        </Col>
      ))}
    </Row>
  );
}
