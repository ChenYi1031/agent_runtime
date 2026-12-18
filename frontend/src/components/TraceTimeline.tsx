import { useEffect, useRef, useState } from "react";
import { Space, Switch, Tag } from "antd";
import { openStream, type TraceEventRow } from "../api";

const EVENT_COLOR: Record<string, string> = {
  task_created: "blue", task_status_changed: "geekblue", plan_generated: "cyan",
  step_started: "blue", step_completed: "green", step_failed: "red",
  tool_call: "cyan", tool_result: "green", approval_required: "orange",
  approval_decided: "gold", checkpoint_saved: "purple", report_finalized: "magenta",
  model_fallback: "volcano", trace: "default", stream_end: "default",
};

export default function TraceTimeline({ runId }: { runId: string }) {
  const [events, setEvents] = useState<TraceEventRow[]>([]);
  const [connected, setConnected] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const boxRef = useRef<HTMLDivElement>(null);
  const lastSeq = useRef(0);

  useEffect(() => {
    setEvents([]);
    lastSeq.current = 0;
    let closed = false;
    let cleanup: (() => void) | undefined;
    const connect = () => {
      if (closed) return;
      cleanup = openStream(
        runId,
        (e) => {
          setConnected(true);
          if (e.seq > lastSeq.current) {
            lastSeq.current = e.seq;
            setEvents((prev) => [...prev, e]);
          }
        },
        () => setConnected(false),
      );
    };
    connect();
    return () => { closed = true; cleanup?.(); };
  }, [runId]);

  useEffect(() => {
    if (autoScroll && boxRef.current) {
      boxRef.current.scrollTop = boxRef.current.scrollHeight;
    }
  }, [events, autoScroll]);

  return (
    <div style={{ padding: 12 }}>
      <Space style={{ marginBottom: 8 }}>
        <Tag color={connected ? "green" : "orange"}>{connected ? "SSE 已连接" : "重连中（Last-Event-ID 补发）"}</Tag>
        <span style={{ color: "#888", fontSize: 12 }}>事件数 {events.length} · last seq {lastSeq.current}</span>
        <Switch checkedChildren="自动滚动" unCheckedChildren="暂停" checked={autoScroll} onChange={setAutoScroll} />
      </Space>
      <div ref={boxRef} style={{ height: 420, overflow: "auto", background: "#fafafa",
        border: "1px solid #eee", borderRadius: 8, padding: 12, fontFamily: "monospace", fontSize: 12 }}>
        {events.map((e) => (
          <div key={e.seq} style={{ padding: "2px 0", borderBottom: "1px dashed #eee" }}>
            <span style={{ color: "#bbb" }}>#{String(e.seq).padStart(4, "0")}</span>{" "}
            <Tag color={EVENT_COLOR[e.type] ?? "default"} style={{ fontSize: 11 }}>{e.type}</Tag>
            {e.step_id && <Tag style={{ fontSize: 11 }}>{e.step_id}</Tag>}
            <span style={{ color: "#555" }}>{JSON.stringify(e.payload).slice(0, 140)}</span>
          </div>
        ))}
        {events.length === 0 && <div style={{ color: "#999" }}>等待事件…</div>}
      </div>
    </div>
  );
}
