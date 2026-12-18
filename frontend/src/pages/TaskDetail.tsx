import { useCallback, useEffect, useState } from "react";
import { Button, Card, Descriptions, Drawer, Space, Spin, Tabs, Tag, message } from "antd";
import { useParams } from "react-router-dom";
import { api, type ApprovalRow, type StepRow, type TaskDetail, type TraceEventRow } from "../api";
import StepGraph from "../components/StepGraph";
import PipelineView from "../components/PipelineView";
import TraceTimeline from "../components/TraceTimeline";

const STATUS_TAG: Record<string, string> = {
  PENDING: "default", RUNNING: "processing", WAITING_APPROVAL: "warning",
  PAUSED: "orange", SUCCEEDED: "success", PARTIAL_SUCCEEDED: "purple",
  FAILED: "error", CANCELLED: "default",
};

export default function TaskDetail() {
  const { runId } = useParams();
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [steps, setSteps] = useState<StepRow[]>([]);
  const [events, setEvents] = useState<TraceEventRow[]>([]);
  const [selected, setSelected] = useState<StepRow | null>(null);
  const [approval, setApproval] = useState<ApprovalRow | null>(null);
  const [acting, setActing] = useState(false);

  const refresh = useCallback(async () => {
    if (!runId) return;
    try {
      const [t, s, aps] = await Promise.all([
        api.getTask(runId), api.getSteps(runId), api.listApprovals(),
      ]);
      setTask(t);
      setSteps(s.steps);
      setApproval(aps.approvals.find((a) => a.run_id === runId && a.status === "pending") ?? null);
    } catch (e) { message.error(String(e)); }
  }, [runId]);

  useEffect(() => { refresh(); }, [refresh]);

  // SSE 双路驱动：事件流既进时间线缓冲，也防抖触发 REST 刷新（节点输出以 REST 为权威）
  useEffect(() => {
    if (!runId) return;
    let timer: number | undefined;
    const cleanup = openStream(runId, (e) => {
      setEvents((prev) => (e.seq > (prev[prev.length - 1]?.seq ?? 0) ? [...prev, e] : prev));
      window.clearTimeout(timer);
      timer = window.setTimeout(refresh, 250);
    }, () => {});
    return () => { cleanup(); window.clearTimeout(timer); };
  }, [runId, refresh]);

  const doAction = async (fn: () => Promise<unknown>, okMsg: string) => {
    setActing(true);
    try { await fn(); message.success(okMsg); await refresh(); }
    catch (e) { message.error(String(e)); }
    finally { setActing(false); }
  };

  if (!task) return <Spin style={{ display: "block", margin: "80px auto" }} />;

  const terminal = ["SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED"].includes(task.status);

  return (
    <div style={{ padding: 24 }}>
      <Card size="small" style={{ marginBottom: 16 }}
        title={<Space><Tag color={STATUS_TAG[task.status]}>{task.status}</Tag>
          <span style={{ fontFamily: "monospace" }}>{task.run_id}</span></Space>}
        extra={
          <Space>
            {!terminal && task.status !== "WAITING_APPROVAL" && (
              <>
                {task.status === "PAUSED"
                  ? <Button size="small" onClick={() => doAction(() => api.resume(task.run_id), "已恢复")}>恢复</Button>
                  : <Button size="small" onClick={() => doAction(() => api.pause(task.run_id), "暂停中（步骤边界生效）")}>暂停</Button>}
                <Button size="small" danger onClick={() => doAction(() => api.cancel(task.run_id), "已取消")}>取消</Button>
              </>
            )}
          </Space>
        }
      >
        <Descriptions size="small" column={4}>
          <Descriptions.Item label="场景">{task.scenario_id}</Descriptions.Item>
          <Descriptions.Item label="客户">{String((task.input as { customer_id?: string }).customer_id ?? "-")}</Descriptions.Item>
          <Descriptions.Item label="模型">{task.model_version}</Descriptions.Item>
          <Descriptions.Item label="Harness">{task.harness_version}</Descriptions.Item>
          <Descriptions.Item label="当前步骤">{task.current_step_id ?? "-"}</Descriptions.Item>
          <Descriptions.Item label="错误码">{task.error_code ?? "-"}</Descriptions.Item>
          <Descriptions.Item label="Tokens">
            {task.tokens_in ?? 0} in / {task.tokens_out ?? 0} out
          </Descriptions.Item>
          <Descriptions.Item label="版本">{task.version}（CAS）</Descriptions.Item>
        </Descriptions>
        {task.status === "WAITING_APPROVAL" && approval && (
          <Card size="small" style={{ marginTop: 12, borderColor: "#fa8c16", background: "#fffbe6" }}
            title="⏸ 审批 gate：调仓建议草稿待审批">
            <Space direction="vertical" size={4}>
              <span>审批类型 {approval.approval_type} · 需要角色 <b>{approval.required_approver_role}</b> · 申请人 {approval.requester_id}</span>
              <span style={{ fontFamily: "monospace", fontSize: 11, color: "#888" }}>
                draft_digest {approval.draft_digest?.slice(0, 24)}… · args_digest {approval.args_digest?.slice(0, 24)}…
              </span>
              <Space>
                <Button type="primary" size="small" loading={acting}
                  onClick={() => doAction(async () => {
                    const r = await api.approve(approval.approval_id);
                    message.info(`令牌已签发 ${r.token_id}，正在 resume`);
                    await api.resumeWithToken(approval.approval_id, r.token_id);
                  }, "审批通过，任务恢复")}>
                  批准并恢复
                </Button>
                <Button size="small" danger loading={acting}
                  onClick={() => doAction(() => api.reject(approval.approval_id), "已拒绝")}>
                  拒绝（任务将失败）
                </Button>
              </Space>
              <span style={{ fontSize: 11, color: "#999" }}>
                注：需以 risk_approver 身份操作（右上角身份切换），申请人自批会被四眼原则拒绝
              </span>
            </Space>
          </Card>
        )}
      </Card>

      <Card size="small">
        <Tabs items={[
          { key: "graph", label: "① 步骤图", children:
            <StepGraph steps={steps} onSelect={setSelected} /> },
          { key: "pipeline", label: "② 链路视图", children:
            <PipelineView steps={steps} events={events} /> },
          { key: "trace", label: "③ Trace 时间线 (SSE)", children:
            <TraceTimeline runId={task.run_id} /> },
        ]} />
      </Card>

      <Drawer title={`节点 ${selected?.step_id ?? ""}`} open={!!selected} onClose={() => setSelected(null)} width={520}>
        {selected && (
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="类型">{selected.type}</Descriptions.Item>
            <Descriptions.Item label="工具">{selected.tool ?? "-"}</Descriptions.Item>
            <Descriptions.Item label="状态">
              <Tag color={STATUS_TAG[selected.status] ?? "default"}>{selected.status}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="错误码">{selected.error_code ?? "-"}</Descriptions.Item>
            <Descriptions.Item label="args_digest" >
              <span style={{ fontFamily: "monospace", fontSize: 11, wordBreak: "break-all" }}>
                {selected.args_digest ?? "-"}
              </span>
            </Descriptions.Item>
            <Descriptions.Item label="draft_digest">
              <span style={{ fontFamily: "monospace", fontSize: 11, wordBreak: "break-all" }}>
                {selected.draft_digest ?? "-"}
              </span>
            </Descriptions.Item>
            <Descriptions.Item label="输出">
              <pre style={{ margin: 0, maxHeight: 300, overflow: "auto", fontSize: 11 }}>
                {selected.output ? JSON.stringify(selected.output, null, 2) : "-"}
              </pre>
            </Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>
    </div>
  );
}

import { openStream } from "../api";
