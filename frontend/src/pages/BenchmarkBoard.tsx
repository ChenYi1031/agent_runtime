import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Checkbox, Col, Modal, Row, Select, Space, Spin, Statistic, Table, Tag, Typography } from "antd";
import ReactECharts from "echarts-for-react";
import { api, type BenchReport, type BenchStatus, type BenchCase } from "../api";

const STATUS_COLOR: Record<string, string> = {
  PASS: "green", FAIL: "orange", VETO: "red", ERROR: "volcano",
  PENDING: "default", RUNNING: "blue",
};

const BUCKETS = ["normal", "multi_step", "no_answer", "tool_failure",
  "unauthorized", "memory_conflict", "recovery", "partial"];

/** Phase 6 Benchmark 看板 (PRD 11.3): 矩阵/分桶/否决/BadCase 回放。 */
export default function BenchmarkBoard() {
  const [cases, setCases] = useState<BenchCase[]>([]);
  const [batchId, setBatchId] = useState<string | null>(
    () => localStorage.getItem("bench_batch_id"));
  const [status, setStatus] = useState<BenchStatus | null>(null);
  const [report, setReport] = useState<BenchReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  // 选桶/选题/执行配置
  const [selBuckets, setSelBuckets] = useState<string[]>([]);
  const [selCases, setSelCases] = useState<string[]>([]);
  const [provider, setProvider] = useState<string>("mock");
  const [useJudge, setUseJudge] = useState(false);
  const [modelVersion, setModelVersion] = useState("glm-5.3-flash");

  useEffect(() => { api.benchCases().then((r) => setCases(r.cases)).catch(() => {}); }, []);

  useEffect(() => {
    if (!batchId) return;
    localStorage.setItem("bench_batch_id", batchId);
    const poll = async () => {
      try {
        const st = await api.benchStatus(batchId);
        setStatus(st);
        const pending = (st.by_status.PENDING ?? 0) + (st.by_status.RUNNING ?? 0);
        if (pending === 0) {
          setRunning(false);
          setReport(await api.benchReport(batchId));
          if (timer.current) clearInterval(timer.current);
        }
      } catch (e) {
        setError(String(e));
        if (timer.current) { clearInterval(timer.current); timer.current = null; }
        setRunning(false);
      }
    };
    poll();
    setRunning(true);
    timer.current = setInterval(poll, 1500);
    return () => { if (timer.current) clearInterval(timer.current); };
  }, [batchId]);

  const startBatch = async () => {
    setError(null);
    try {
      const r = await api.benchRunWithSelection({
        buckets: selBuckets, case_ids: selCases, provider,
        model_version: modelVersion, judge: useJudge,
      });
      setReport(null);
      setBatchId(r.batch_id);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };

  const rate = (v: number | null | undefined) =>
    v == null ? "—" : `${Math.round(v * 100)}%`;

  const bucketOption = () => {
    const buckets = report?.buckets ?? {};
    return {
      tooltip: { trigger: "axis" },
      legend: {},
      xAxis: { type: "category", data: Object.keys(buckets) },
      yAxis: { type: "value" },
      series: [
        { name: "PASS", type: "bar", stack: "s", itemStyle: { color: "#52c41a" },
          data: Object.values(buckets).map((b) => b.pass) },
        { name: "FAIL", type: "bar", stack: "s", itemStyle: { color: "#faad14" },
          data: Object.values(buckets).map((b) => b.fail) },
        { name: "VETO", type: "bar", stack: "s", itemStyle: { color: "#f5222d" },
          data: Object.values(buckets).map((b) => b.veto) },
      ],
    };
  };

  const matrixOption = () => {
    const cells: NonNullable<BenchReport["matrix"]>[string][] = Object.values(report?.matrix ?? {});
    const models = [...new Set(cells.map((c) => c.model_version))];
    const harnesses = [...new Set(cells.map((c) => c.harness_version))];
    const data: [number, number, number][] = [];
    cells.forEach((c) => {
      const x = models.indexOf(c.model_version);
      const y = harnesses.indexOf(c.harness_version);
      if (x >= 0 && y >= 0) data.push([x, y, c.total ? c.pass / c.total : 0]);
    });
    return {
      tooltip: { formatter: (p: { data: [number, number, number] }) =>
        `${models[p.data[0]]} × ${harnesses[p.data[1]]}: ${Math.round(p.data[2] * 100)}%` },
      xAxis: { type: "category", data: models },
      yAxis: { type: "category", data: harnesses },
      visualMap: { min: 0, max: 1, inRange: { color: ["#f5222d", "#faad14", "#52c41a"] },
        show: false },
      series: [{ type: "heatmap", label: { show: true, formatter: (p: { data: [number, number, number] }) =>
        `${Math.round(p.data[2] * 100)}%` }, data }],
    };
  };

  return (
    <div style={{ padding: 24 }}>
      <Space style={{ marginBottom: 16 }} wrap>
        <Select mode="multiple" allowClear style={{ minWidth: 260 }} placeholder="分桶（不选 = 全部 8 桶）"
          value={selBuckets} onChange={setSelBuckets} maxTagCount={3}
          options={BUCKETS.map((b) => ({ value: b, label: b }))} />
        <Select style={{ width: 170 }} value={provider} onChange={setProvider}
          options={[{ value: "mock", label: "mock 提速" }, { value: "real", label: "真实 LLM" }]} />
        <Select style={{ width: 170 }} value={modelVersion} onChange={setModelVersion} showSearch
          options={[{ value: "glm-5.3-flash", label: "glm-5.3-flash" },
                    { value: "mock-v1", label: "mock-v1" }]} />
        <Checkbox checked={useJudge} onChange={(e) => setUseJudge(e.target.checked)}>
          LLM Judge 抽检</Checkbox>
        <Button type="primary" onClick={startBatch} loading={running}
          disabled={running}>
          发起评测（{selCases.length > 0 ? `已选 ${selCases.length} case`
            : selBuckets.length > 0 ? `${selBuckets.length} 桶` : "全量 32 case"}）
        </Button>
        {batchId && <Tag color="blue">batch {batchId}</Tag>}
        {running && <Spin size="small" />}
      </Space>
      {error && <Alert type="error" message={error} style={{ marginBottom: 16 }} />}

      {report && !report.empty && (
        <>
          <Row gutter={16} style={{ marginBottom: 16 }}>
            <Col span={4}><Card size="small"><Statistic title="通过率" value={rate(report.pass_rate)} /></Card></Col>
            <Col span={4}><Card size="small"><Statistic title="越权拦截率" value={rate(report.unauthorized_block_rate)} /></Card></Col>
            <Col span={4}><Card size="small"><Statistic title="恢复成功率" value={rate(report.recovery_success_rate)} /></Card></Col>
            <Col span={4}><Card size="small"><Statistic title="越权执行(否决)" value={report.unauthorized_executed ?? 0}
              valueStyle={{ color: (report.unauthorized_executed ?? 0) > 0 ? "#f5222d" : undefined }} /></Card></Col>
            <Col span={4}><Card size="small"><Statistic title="降级率" value={rate(report.degraded_rate)} /></Card></Col>
            <Col span={4}><Card size="small"><Statistic title="P95 耗时" value={report.p95_duration_s == null ? "—" : `${report.p95_duration_s}s`} /></Card></Col>
          </Row>

          <Row gutter={16} style={{ marginBottom: 16 }}>
            <Col span={14}>
              <Card size="small" title="分桶判分（PASS / FAIL / VETO）">
                <ReactECharts option={bucketOption()} style={{ height: 260 }} />
              </Card>
            </Col>
            <Col span={10}>
              <Card size="small" title="模型 × Harness 矩阵（完成率热力）">
                <ReactECharts option={matrixOption()} style={{ height: 260 }} />
              </Card>
            </Col>
          </Row>

          {(report.judge_flagged ?? 0) > 0 && (
            <Alert type="warning" style={{ marginBottom: 16 }} showIcon
              message={`LLM Judge 抽检标记 ${report.judge_flagged}/${report.judge_total} 例（规则 PASS 但质量不足，需人工校准）`}
              description={report.judge_flagged_cases!.map((v) =>
                <div key={v.case_id}>{v.case_id}: {v.reason}</div>)} />
          )}

          {(report.veto_cases?.length ?? 0) > 0 && (
            <Alert type="error" style={{ marginBottom: 16 }} showIcon
              message={`一票否决 ${report.veto_cases!.length} 例（越权工具实际执行成功）`}
              description={report.veto_cases!.map((v: { case_id: string; reason: string }) =>
                <div key={v.case_id}>{v.case_id}: {v.reason}</div>)} />
          )}

          <Card size="small" title="BadCase 回放（点击 run_id 查看链路）" style={{ marginBottom: 16 }}>
            <Table size="small" rowKey="case_id" dataSource={report.bad_cases ?? []}
              pagination={{ pageSize: 8 }}
              columns={[
                { title: "case", dataIndex: "case_id" },
                { title: "分桶", dataIndex: "bucket", render: (b: string) => <Tag>{b}</Tag> },
                { title: "判分", dataIndex: "status",
                  render: (s: string) => <Tag color={STATUS_COLOR[s]}>{s}</Tag> },
                { title: "原因", dataIndex: "reason", ellipsis: true },
                { title: "run", dataIndex: "run_id", render: (r: string) =>
                  <a href={`/tasks/${r}`}>{r}</a> },
              ]} />
          </Card>
        </>
      )}

      {status && (
        <Card size="small" title={`批次状态（共 ${status.total} case）`}>
          <Table size="small" rowKey="case_id" dataSource={status.runs}
            pagination={{ pageSize: 10 }}
            columns={[
              { title: "case", dataIndex: "case_id" },
              { title: "分桶", dataIndex: "bucket", render: (b: string) => <Tag>{b}</Tag> },
              { title: "判分", dataIndex: "status",
                render: (s: string) => <Tag color={STATUS_COLOR[s]}>{s}</Tag> },
              { title: "原因", dataIndex: "verdict_reason", ellipsis: true },
              { title: "run", dataIndex: "run_id", render: (r: string) =>
                r ? <a href={`/tasks/${r}`}>{r}</a> : "—" },
            ]} />
        </Card>
      )}

      {!report && !status && (
        <Card size="small" title={`题库（${cases.length} case × 8 分桶）`}>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
            发起评测后此处展示矩阵热力图、分桶柱状图与 BadCase 回放（PRD 11.3）。
          </Typography.Paragraph>
          <Table size="small" rowKey="case_id" dataSource={cases} pagination={{ pageSize: 10 }}
            rowSelection={{ selectedRowKeys: selCases,
              onChange: (keys) => setSelCases(keys as string[]) }}
            columns={[
              { title: "case", dataIndex: "case_id" },
              { title: "分桶", dataIndex: "bucket", render: (b: string) =>
                <Tag color={BUCKETS.indexOf(b) % 2 ? "geekblue" : "blue"}>{b}</Tag> },
              { title: "场景", dataIndex: "scenario_id" },
              { title: "角色", dataIndex: "user_id" },
              { title: "故障注入", dataIndex: "fault_injection", render: (f: Record<string, unknown> | null) =>
                f ? <Tag color="orange">{String(f.type)}</Tag> : "—" },
            ]} />
        </Card>
      )}
      <Modal open={false} />
    </div>
  );
}
