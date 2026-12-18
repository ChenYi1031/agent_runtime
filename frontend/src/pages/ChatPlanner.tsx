import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Input, Space, Spin, Table, Tag, Typography } from "antd";
import { SendOutlined } from "@ant-design/icons";
import { api, type ChatMessage, type PlanStep } from "../api";

const STEP_TYPE_COLOR: Record<string, string> = {
  tool_call: "blue", llm_generate: "geekblue", approval_gate: "orange",
  validate: "cyan", memory_read: "green", memory_write: "green",
};

/** Phase 7 对话规划：自然语言 -> 规划 -> 任务 -> 链路回放。 */
export default function ChatPlanner() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.chatHistory().then((r) => setMessages(r.messages)).catch(() => {});
  }, []);
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [messages]);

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
      const reply = await api.chatSend(content);
      setMessages((m) => [...m, reply]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };

  const planSteps = (m: ChatMessage): PlanStep[] =>
    ((m.plan?.steps as PlanStep[]) ?? []);

  return (
    <div style={{ padding: 24, maxWidth: 960, margin: "0 auto" }}>
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        直接输入任务，Agent 规划并执行（可映射内置场景，或动态生成多步计划）。
        任务创建后点击 run_id 查看完整链路。外部写操作自动前置审批 gate。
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
                  { title: "步骤", dataIndex: "step_id", width: 70 },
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
        <Input placeholder="例如：给客户 c_zhang 做一次风险复盘 / 调研客户 c_05 并生成报告"
          value={input} onChange={(e) => setInput(e.target.value)}
          onPressEnter={send} disabled={sending} />
        <Button type="primary" icon={<SendOutlined />} onClick={send}
          loading={sending} disabled={!input.trim()}>发送</Button>
      </Space.Compact>
    </div>
  );
}
