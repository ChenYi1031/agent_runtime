import { useEffect, useState } from "react";
import { Button, Card, Col, Drawer, Form, Row, Select, Space, Tag, message } from "antd";
import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { api, type TaskBrief } from "../api";
import { useIdentity } from "../store";

const STATUS_COLORS: Record<string, string> = {
  PENDING: "default", RUNNING: "processing", WAITING_APPROVAL: "warning",
  PAUSED: "orange", SUCCEEDED: "success", PARTIAL_SUCCEEDED: "purple",
  FAILED: "error", CANCELLED: "default",
};

export default function TaskList() {
  const [tasks, setTasks] = useState<TaskBrief[]>([]);
  const [statusFilter, setStatusFilter] = useState<string | undefined>();
  const [loading, setLoading] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [form] = Form.useForm();
  const navigate = useNavigate();
  const userId = useIdentity((s) => s.userId);

  const load = async () => {
    setLoading(true);
    try { setTasks((await api.listTasks(statusFilter)).tasks); }
    catch (e) { message.error(String(e)); }
    finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [statusFilter, userId]);

  const scenarios = [
    { id: "zhang_review_no_business_approval_v1", name: "张总复盘（无审批 8 步）" },
    { id: "zhang_review_v1", name: "张总复盘（完整版，s6b 审批 gate）" },
    { id: "contract_review_v1", name: "合同条款审查" },
    { id: "ticket_triage_v1", name: "工单分诊" },
    { id: "data_report_v1", name: "数据报告生成" },
  ];
  const customers = ["c_zhang", "c_01", "c_02", "c_03", "c_04", "c_06"];

  const onCreate = async () => {
    const { scenario_id, customer_id } = await form.validateFields();
    try {
      const { run_id } = await api.createTask(scenario_id, customer_id);
      message.success(`任务已创建 ${run_id}`);
      setCreateOpen(false);
      navigate(`/tasks/${run_id}`);
    } catch (e) { message.error(String(e)); }
  };

  return (
    <div style={{ padding: 24 }}>
      <Space style={{ marginBottom: 16, width: "100%", justifyContent: "space-between" }}>
        <Space>
          <Select
            allowClear placeholder="按状态筛选" style={{ width: 200 }}
            options={Object.keys(STATUS_COLORS).map((s) => ({ value: s, label: s }))}
            onChange={(v) => setStatusFilter(v)}
          />
          <Button icon={<ReloadOutlined />} onClick={load} loading={loading}>刷新</Button>
        </Space>
        <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
          创建任务
        </Button>
      </Space>
      <Row gutter={[16, 16]}>
        {tasks.map((t) => (
          <Col key={t.run_id} xs={24} sm={12} lg={8} xl={6}>
            <Card hoverable onClick={() => navigate(`/tasks/${t.run_id}`)}
              title={<span style={{ fontFamily: "monospace", fontSize: 13 }}>{t.run_id}</span>}>
              <Space direction="vertical" size={4} style={{ width: "100%" }}>
                <Tag color={STATUS_COLORS[t.status] ?? "default"}>{t.status}</Tag>
                <span style={{ fontSize: 12, color: "#666" }}>{t.scenario_id}</span>
                <span style={{ fontSize: 12, color: "#999" }}>
                  模型 {t.model_version} · Harness {t.harness_version}
                </span>
                <span style={{ fontSize: 12, color: "#999" }}>
                  当前步骤 {t.current_step_id ?? "-"} · {new Date(t.created_at).toLocaleTimeString()}
                </span>
              </Space>
            </Card>
          </Col>
        ))}
      </Row>
      <Drawer title="创建任务" open={createOpen} onClose={() => setCreateOpen(false)} width={420}
        extra={<Button type="primary" onClick={onCreate}>创建</Button>}>
        <Form form={form} layout="vertical" initialValues={{ scenario_id: "zhang_review_v1", customer_id: "c_zhang" }}>
          <Form.Item name="scenario_id" label="场景模板" rules={[{ required: true }]}>
            <Select options={scenarios.map((s) => ({ value: s.id, label: s.name }))} />
          </Form.Item>
          <Form.Item name="customer_id" label="客户" rules={[{ required: true }]}>
            <Select options={customers.map((c) => ({ value: c, label: c }))} />
          </Form.Item>
        </Form>
      </Drawer>
    </div>
  );
}
