import { useEffect, useState } from "react";
import { Alert, Button, Card, Col, Input, InputNumber, message, Row, Select, Space, Tag, Typography } from "antd";
import { api } from "../api";

type Field = { value: unknown; source: string; set?: boolean };

/** Phase 7 设置页：LLM 接入可视化配置（仅 admin；保存即热更新，无需重启）。 */
export default function Settings() {
  const [fields, setFields] = useState<Record<string, Field>>({});
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  const load = () => {
    api.getLLMSettings().then((r) => {
      setFields(r);
      setDraft({
        provider: String(r.provider?.value ?? "mock"),
        base_url: String(r.base_url?.value ?? ""),
        model: String(r.model?.value ?? ""),
        max_tokens: Number(r.max_tokens?.value ?? 8192),
        timeout_s: Number(r.timeout_s?.value ?? 60),
        thinking: String(r.thinking?.value ?? "disabled"),
        embedding_dim: Number(r.embedding_dim?.value ?? 64),
      });
    }).catch((e) => setError(String(e)));
  };
  useEffect(load, []);

  const buildPatch = () => {
    const patch: Record<string, unknown> = { ...draft };
    const apiKey = String(draft.api_key ?? "").trim();
    if (!apiKey) delete patch.api_key; // 留空 = 保持现有 key
    return patch;
  };

  const save = async () => {
    setSaving(true); setError(null);
    try {
      await api.saveLLMSettings(buildPatch());
      message.success("已保存并热更新（无需重启）");
      const apiKey = draft.api_key;
      load();
      setDraft((d) => ({ ...d, api_key: apiKey ? undefined : d.api_key }));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setSaving(false); }
  };

  const test = async () => {
    setTesting(true); setTestResult(null);
    try {
      const patch = buildPatch();
      const r = await api.testLLM({ base_url: patch.base_url, api_key: draft.api_key, model: patch.model });
      setTestResult(r.ok
        ? { ok: true, text: `连通 ✓  模型 ${r.model}  回复: ${r.reply}` }
        : { ok: false, text: `失败: ${r.error}` });
    } catch (e) { setTestResult({ ok: false, text: String(e) }); }
    finally { setTesting(false); }
  };

  const src = (k: string) => fields[k] && <Tag style={{ marginLeft: 8 }}
    color={fields[k].source === "db" ? "purple" : "default"}>
    {fields[k].source === "db" ? "界面设置" : ".env 默认"}</Tag>;

  return (
    <div style={{ padding: 24, maxWidth: 860, margin: "0 auto" }}>
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        LLM 接入设置（仅 admin 可见可改）。保存在数据库并立即热更新，无需重启后端；
        「界面设置」的值优先于 .env。API Key 留空表示保持现有值不变。
      </Typography.Paragraph>
      {error && <Alert type="error" message={error} style={{ marginBottom: 12 }} />}
      {testResult && <Alert style={{ marginBottom: 12 }} showIcon
        type={testResult.ok ? "success" : "error"} message={testResult.text} />}

      <Card size="small" title="LLM 接入">
        <Space direction="vertical" style={{ width: "100%" }} size={12}>
          <Row gutter={12}>
            <Col span={8}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>Provider</Typography.Text>
              <Select style={{ width: "100%" }} value={String(draft.provider ?? "mock")}
                onChange={(v) => setDraft((d) => ({ ...d, provider: v }))}
                options={[{ value: "mock", label: "mock（离线确定性）" },
                          { value: "real", label: "real（真实网关）" }]} />
            </Col>
            <Col span={16}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                模型名（用 /v1/models 查到的实际名）{src("model")}</Typography.Text>
              <Input value={String(draft.model ?? "")}
                onChange={(e) => setDraft((d) => ({ ...d, model: e.target.value }))} />
            </Col>
          </Row>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              Base URL（Anthropic 兼容网关）{src("base_url")}</Typography.Text>
            <Input value={String(draft.base_url ?? "")}
              onChange={(e) => setDraft((d) => ({ ...d, base_url: e.target.value }))}
              placeholder="https://www.aiping.cn/api/v1/anthropic" />
          </div>
          <Row gutter={12}>
            <Col span={12}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                API Key {fields.api_key?.set ? `（已设置 ***${String(fields.api_key.value).slice(-4)}）` : "（未设置）"}</Typography.Text>
              <Input.Password value={String(draft.api_key ?? "")} placeholder="留空 = 保持现有"
                onChange={(e) => setDraft((d) => ({ ...d, api_key: e.target.value }))} />
            </Col>
            <Col span={6}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>Max Tokens{src("max_tokens")}</Typography.Text>
              <InputNumber style={{ width: "100%" }} min={256} max={131072}
                value={Number(draft.max_tokens ?? 8192)}
                onChange={(v) => setDraft((d) => ({ ...d, max_tokens: v ?? 8192 }))} />
            </Col>
            <Col span={6}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>超时秒{src("timeout_s")}</Typography.Text>
              <InputNumber style={{ width: "100%" }} min={5} max={600}
                value={Number(draft.timeout_s ?? 60)}
                onChange={(v) => setDraft((d) => ({ ...d, timeout_s: v ?? 60 }))} />
            </Col>
          </Row>
          <Row gutter={12}>
            <Col span={8}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>Thinking{src("thinking")}</Typography.Text>
              <Select style={{ width: "100%" }} value={String(draft.thinking ?? "disabled")}
                onChange={(v) => setDraft((d) => ({ ...d, thinking: v }))}
                options={[{ value: "disabled", label: "disabled（推荐）" },
                          { value: "enabled", label: "enabled" }]} />
            </Col>
            <Col span={8}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>嵌入维度（语义记忆）{src("embedding_dim")}</Typography.Text>
              <InputNumber style={{ width: "100%" }} min={16} max={1536}
                value={Number(draft.embedding_dim ?? 64)}
                onChange={(v) => setDraft((d) => ({ ...d, embedding_dim: v ?? 64 }))} />
            </Col>
          </Row>
          <Space>
            <Button onClick={test} loading={testing}>测试连通</Button>
            <Button type="primary" onClick={save} loading={saving}>保存并生效</Button>
          </Space>
        </Space>
      </Card>
    </div>
  );
}
