import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Input, Space, Spin, Table, Tag, Typography } from "antd";
import { MessageOutlined, PlusOutlined, SendOutlined } from "@ant-design/icons";
import { api, type ChatMessage, type PlanStep } from "../api";

const TASK_STATUS_COLOR: Record<string, string> = {
  SUCCEEDED: "green", PARTIAL_SUCCEEDED: "orange", FAILED: "red",
  WAITING_APPROVAL: "gold", RUNNING: "blue", PENDING: "default", CANCELLED: "default",
};

/** 任务结果卡片：对话内直接展示生成内容，链路入口放折叠区底部。 */
function TaskResultCard({ runId }: { runId: string }) {
  const [status, setStatus] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [content, setContent] = useState<string>("");
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const task = await api.getTask(runId);
        if (!alive) return;
        setStatus(task.status);
        setErrorCode(task.error_code);
        const steps = (await api.getSteps(runId)).steps;
        // 取最后一个成功 llm_generate 步骤的长文本字段作为生成内容
        for (const s of [...steps].reverse()) {
          if (s.status === "SUCCEEDED" && s.type === "llm_generate" && s.output) {
            const texts = Object.entries(s.output)
              .filter(([k, v]) => k !== "echo" && k !== "result" && typeof v === "string" && v.length > 60)
              .sort((a, b) => (b[1] as string).length - (a[1] as string).length);
            if (texts.length) { setContent(texts[0][1] as string); break; }
          }
        }
      } catch { /* 轮询会重试 */ }
      finally { if (alive) setLoading(false); }
    };
    load();
    const timer = setInterval(() => {
      api.getTask(runId).then((t) => {
        if (!alive) return;
        setStatus(t.status);
        if (["SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED", "WAITING_APPROVAL"].includes(t.status)) {
          clearInterval(timer);
          setLoading(false);
          api.getSteps(runId).then((r) => {
            if (!alive) return;
            for (const s of [...r.steps].reverse()) {
              if (s.status === "SUCCEEDED" && s.type === "llm_generate" && s.output) {
                const texts = Object.entries(s.output)
                  .filter(([k, v]) => k !== "echo" && k !== "result" && typeof v === "string" && v.length > 60)
                  .sort((a, b) => (b[1] as string).length - (a[1] as string).length);
                if (texts.length) { setContent(texts[0][1] as string); break; }
              }
            }
          }).catch(() => {});
        }
      }).catch(() => {});
    }, 2000);
    return () => { alive = false; clearInterval(timer); };
  }, [runId]);

  if (loading && status === null) return <Spin size="small" style={{ marginTop: 6 }} />;
  return (
    <Card size="small" style={{ marginTop: 8, background: "#fafafa" }}
      title={<Space>
        <Tag color={TASK_STATUS_COLOR[status ?? ""]}>{status ?? "..."}</Tag>
        {errorCode && <Tag color="red">{errorCode}</Tag>}
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>任务结果</Typography.Text>
      </Space>}
      extra={<Button size="small" type="link" onClick={() => setOpen(!open)}>
        {open ? "收起详情" : "查看详情"}</Button>}>
      {!open && content && (
        <Typography.Paragraph style={{ marginBottom: 0, fontSize: 13, whiteSpace: "pre-wrap" }}
          ellipsis={{ rows: 6, expandable: false }}>
          {content}
        </Typography.Paragraph>
      )}
      {open && (
        <>
          {content
            ? <Typography.Paragraph style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{content}</Typography.Paragraph>
            : <Typography.Text type="secondary" style={{ fontSize: 12 }}>（无可展示的生成内容，请进链路查看步骤明细）</Typography.Text>}
          <div><a href={`/tasks/${runId}`}>打开完整链路视图 →</a></div>
        </>
      )}
    </Card>
  );
}

const STEP_TYPE_COLOR: Record<string, string> = {
  tool_call: "blue", llm_generate: "geekblue", approval_gate: "orange",
  validate: "cyan", memory_read: "green", memory_write: "green",
};

interface ChatSession {
  session_id: string; messages: number; preview: string;
  last_action: string | null; last_run_id: string | null; started_at: string | null;
}

/** Phase 7 对话规划：会话侧边栏 + 自然语言 -> 规划 -> 任务 -> 链路回放。 */
export default function ChatPlanner() {
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [sessionId, setSessionId] = useState<string>(
    () => localStorage.getItem("chat_session_id") || "");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const loadSessions = () => {
    api.chatSessions().then((r) => setSessions(r.sessions)).catch(() => {});
  };

  const loadMessages = (sid: string) => {
    api.chatHistory(200, sid || undefined).then((r) => {
      setMessages(r.messages);
      if (r.session_id) {
        setSessionId(r.session_id);
        localStorage.setItem("chat_session_id", r.session_id);
      }
    }).catch(() => {});
  };

  useEffect(() => { loadSessions(); loadMessages(sessionId); }, []);

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [messages]);

  const newSession = () => {
    const sid = Math.random().toString(16).slice(2, 18);
    setSessionId(sid);
    localStorage.setItem("chat_session_id", sid);
    setMessages([]);
    setInput("");
  };

  const switchSession = (sid: string) => {
    setSessionId(sid);
    localStorage.setItem("chat_session_id", sid);
    loadMessages(sid);
  };

  const send = async () => {
    const content = input.trim();
    if (!content || sending) return;
    setInput("");
    setError(null);
    setMessages((m) => [...m, {
      id: Date.now(), role: "user", content, plan: null, run_id: null,
      action: null, created_at: null,
    }]);
    setSending(true);
    try {
      const reply = await api.chatSend(content, sessionId || undefined);
      setMessages((m) => [...m, reply]);
      if (reply.session_id) {
        setSessionId(reply.session_id);
        localStorage.setItem("chat_session_id", reply.session_id);
      }
      loadSessions();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };

  const planSteps = (m: ChatMessage): PlanStep[] =>
    ((m.plan?.steps as PlanStep[]) ?? []);

  return (
    <div style={{ padding: 24, display: "flex", gap: 16, maxWidth: 1200, margin: "0 auto" }}>
      {/* 会话侧边栏 */}
      <Card size="small" title="历史会话" style={{ width: 250, flexShrink: 0, alignSelf: "flex-start" }}
        extra={<Button size="small" type="primary" icon={<PlusOutlined />}
          onClick={newSession}>新会话</Button>}>
        {sessions.length === 0 && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无会话</Typography.Text>
        )}
        <Space direction="vertical" style={{ width: "100%" }} size={6}>
          {sessions.map((s) => (
            <Card key={s.session_id} size="small" hoverable
              onClick={() => switchSession(s.session_id)}
              style={{ borderColor: s.session_id === sessionId ? "#1677ff" : undefined,
                       background: s.session_id === sessionId ? "#e6f4ff" : undefined }}>
              <Typography.Text style={{ fontSize: 12 }} ellipsis>
                <MessageOutlined /> {s.preview || "(空会话)"}
              </Typography.Text>
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                  {s.messages} 条 · {s.started_at ? new Date(s.started_at).toLocaleDateString() : ""}
                </Typography.Text>
                {s.last_run_id && <a href={`/tasks/${s.last_run_id}`}
                  onClick={(e) => e.stopPropagation()}
                  style={{ fontSize: 11, marginLeft: 6 }}>链路</a>}
              </div>
            </Card>
          ))}
        </Space>
      </Card>

      {/* 对话区 */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          直接输入任务（不限领域），Agent 规划并执行。任务创建后点击 run_id 查看完整链路。
        </Typography.Paragraph>
        {error && <Alert type="error" message={error} style={{ marginBottom: 12 }} />}

        <Space direction="vertical" style={{ width: "100%" }} size={12}>
          {messages.map((m) => (
            <Card key={m.id} size="small"
              style={{
                alignSelf: m.role === "user" ? "flex-end" : "flex-start",
                width: m.role === "user" ? "70%" : "92%",
                marginLeft: m.role === "user" ? "auto" : 0,
                background: m.role === "user" ? "#e6f4ff" : "#fff",
              }}>
              <Typography.Text>{m.content}</Typography.Text>
              {m.action && m.action !== "answer" && (
                <div style={{ marginTop: 6 }}>
                  <Tag color={m.action === "plan_rejected" ? "red" : "purple"}>
                    {m.action === "create_task" ? "映射内置场景"
                      : m.action === "custom_plan" ? "动态生成计划"
                      : m.action === "plan_rejected" ? "计划校验未通过"
                      : "需要澄清"}
                  </Tag>
                  {m.run_id && <a href={`/tasks/${m.run_id}`}>查看链路 {m.run_id}</a>}
                </div>
              )}
              {m.run_id && m.role === "assistant" && <TaskResultCard runId={m.run_id} />}
              {planSteps(m).length > 0 && (
                <Table size="small" style={{ marginTop: 8 }} rowKey="step_id"
                  pagination={false}
                  dataSource={planSteps(m)}
                  columns={[
                    { title: "步骤", dataIndex: "step_id", width: 80 },
                    { title: "类型", dataIndex: "type", width: 110,
                      render: (t: string) => <Tag color={STEP_TYPE_COLOR[t] ?? "default"}>{t}</Tag> },
                    { title: "工具", dataIndex: "tool", render: (t: string | undefined) => t ?? "—" },
                    { title: "依赖", dataIndex: "depends_on",
                      render: (d: string[] | undefined) => (d?.length ? d.join(", ") : "—") },
                  ]} />
              )}
            </Card>
          ))}
          {sending && <Spin size="small" />}
        </Space>
        <div ref={bottom} />

        <Space.Compact style={{ width: "100%", marginTop: 16 }}>
          <Input placeholder="例如：预算五百，义乌出发，浙江省内两天一夜双人游攻略"
            value={input} onChange={(e) => setInput(e.target.value)}
            onPressEnter={send} disabled={sending} />
          <Button type="primary" icon={<SendOutlined />} onClick={send}
            loading={sending} disabled={!input.trim()}>发送</Button>
        </Space.Compact>
      </div>
    </div>
  );
}
