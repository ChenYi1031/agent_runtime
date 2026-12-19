import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Input, Space, Spin, Table, Tag, Typography } from "antd";
import { MessageOutlined, PlusOutlined, SendOutlined } from "@ant-design/icons";
import { api, type ChatMessage, type PlanStep } from "../api";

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
