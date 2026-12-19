export interface TaskBrief {
  run_id: string; status: string; scenario_id: string; scenario_version: string;
  user_id: string; model_version: string; harness_version: string;
  current_step_id: string | null; created_at: string;
}
export interface TaskDetail extends TaskBrief {
  tenant_id: string; version: number; input: Record<string, unknown>; error_code: string | null;
  updated_at: string; tokens_in?: number; tokens_out?: number;
}
export interface StepRow {
  step_id: string; name: string; type: string; tool: string | null; status: string;
  args_digest: string | null; draft_digest: string | null;
  output: Record<string, unknown> | null; error_code: string | null; retry_count: number;
}
export interface TraceEventRow {
  seq: number; event_id: string; type: string; step_id: string | null;
  payload: Record<string, unknown>; created_at: string;
}
export interface ApprovalRow {
  approval_id: string; run_id: string; step_id: string; approval_type: string;
  tool_name: string | null; status: string; requester_id: string; approver_id: string | null;
  required_approver_role: string; approval_policy: string;
  args_digest: string | null; draft_digest: string | null; created_at: string;
}

const HEADERS = (): HeadersInit => ({
  "X-Tenant-Id": localStorage.getItem("tenant_id") || "t1",
  "X-User-Id": localStorage.getItem("user_id") || "t1_analyst_1",
  "Content-Type": "application/json",
});

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, { ...init, headers: HEADERS() });
  if (!resp.ok) {
    let detail = `${resp.status}`;
    try { detail = (await resp.json()).detail ?? detail; } catch { /* noop */ }
    throw new Error(detail);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  listTasks: (status?: string) =>
    req<{ total: number; tasks: TaskBrief[] }>(`/api/v1/tasks${status ? `?status=${status}` : ""}`),
  getTask: (id: string) => req<TaskDetail>(`/api/v1/tasks/${id}`),
  getSteps: (id: string) => req<{ run_id: string; steps: StepRow[] }>(`/api/v1/tasks/${id}/steps`),
  getEvents: (id: string, after = 0) =>
    req<{ run_id: string; last_seq: number; events: TraceEventRow[] }>(`/api/v1/tasks/${id}/events?after=${after}`),
  pause: (id: string) => req<{ run_id: string; status: string }>(`/api/v1/tasks/${id}/pause`, { method: "POST" }),
  resume: (id: string) => req<{ run_id: string; status: string }>(`/api/v1/tasks/${id}/resume`, { method: "POST" }),
  cancel: (id: string) => req<{ run_id: string; status: string }>(`/api/v1/tasks/${id}/cancel`, { method: "POST" }),
  createTask: (scenario_id: string, customer_id: string) =>
    req<{ run_id: string }>("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({ scenario_id, input: { customer_id } }),
    }),
  listApprovals: (status?: string) =>
    req<{ approvals: ApprovalRow[] }>(`/api/v1/approvals${status ? `?status=${status}` : ""}`),
  approve: (id: string) => req<{ ok: boolean; token_id: string }>(`/api/v1/approvals/${id}/approve`, { method: "POST", body: "{}" }),
  reject: (id: string) => req<{ ok: boolean }>(`/api/v1/approvals/${id}/reject`, { method: "POST", body: "{}" }),
  resumeWithToken: (id: string, tokenId: string) =>
    req<{ run_id: string }>(`/api/v1/approvals/${id}/resume`, { method: "POST", body: JSON.stringify({ token_id: tokenId }) }),
  benchCases: () => req<{ total: number; cases: BenchCase[] }>("/api/v1/benchmarks/cases"),
  benchRun: () => req<{ batch_id: string; cases: number; status: string }>("/api/v1/benchmarks/runs", {
    method: "POST",
    body: JSON.stringify({ case_version: "1.0.0", model_version: "mock-v1",
      harness_version: "harness_v1", provider: "mock" }),
  }),
  benchStatus: (batchId: string) =>
    req<BenchStatus>(`/api/v1/benchmarks/runs/${batchId}/status`),
  benchReport: (batchId: string) =>
    req<BenchReport>(`/api/v1/benchmarks/reports?batch_id=${batchId}`),
  chatSend: (content: string, sessionId?: string) =>
    req<ChatMessage>("/api/v1/chat/messages", {
      method: "POST", body: JSON.stringify({ content, session_id: sessionId }),
    }),
  chatHistory: (limit = 50, sessionId?: string) =>
    req<{ total: number; session_id: string; messages: ChatMessage[] }>(
      `/api/v1/chat/messages?limit=${limit}${sessionId ? `&session_id=${sessionId}` : ""}`),
  chatSessions: () =>
    req<{ total: number; sessions: { session_id: string; messages: number; preview: string;
      last_action: string | null; last_run_id: string | null; started_at: string | null }[] }>(
      "/api/v1/chat/sessions"),
  getLLMSettings: () => req<{ [k: string]: { value: unknown; source: string; set?: boolean } }>(
    "/api/v1/settings/llm"),
  saveLLMSettings: (patch: Record<string, unknown>) =>
    req<{ ok: boolean; applied: Record<string, unknown> }>("/api/v1/settings/llm", {
      method: "PUT", body: JSON.stringify(patch),
    }),
  testLLM: (patch: Record<string, unknown>) =>
    req<{ ok: boolean; model?: string; reply?: string; error?: string }>(
      "/api/v1/settings/llm/test", { method: "POST", body: JSON.stringify(patch) }),
  benchRunWithSelection: (opts: { buckets?: string[]; case_ids?: string[]; provider: string;
    model_version: string; judge?: boolean }) =>
    req<{ batch_id: string; cases: number; status: string }>("/api/v1/benchmarks/runs", {
      method: "POST",
      body: JSON.stringify({ case_version: "1.0.0", model_version: opts.model_version,
        harness_version: "harness_v1", provider: opts.provider,
        judge_version: opts.judge ? "llm-judge-v1" : null,
        buckets: opts.buckets?.length ? opts.buckets : null,
        case_ids: opts.case_ids?.length ? opts.case_ids : null }),
    }),
};

export function openStream(runId: string, onEvent: (e: TraceEventRow) => void, onEnd?: () => void): () => void {
  const es = new EventSource(`/api/v1/tasks/${runId}/stream`);
  let lastId = 0;
  es.onmessage = (ev) => {
    lastId = Number(ev.lastEventId) || lastId;
    try { onEvent(JSON.parse(ev.data) as TraceEventRow); } catch { /* noop */ }
  };
  // named events carry the same payload; EventSource dispatches per event type
  const handler = (ev: MessageEvent) => {
    lastId = Number(ev.lastEventId) || lastId;
    try { onEvent(JSON.parse(ev.data) as TraceEventRow); } catch { /* noop */ }
  };
  for (const t of ["task_created","task_status_changed","plan_generated","plan_rejected","step_started",
    "step_completed","step_failed","tool_call","tool_result","approval_required","approval_decided",
    "checkpoint_saved","report_finalized","model_fallback","trace","stream_end"]) {
    es.addEventListener(t, handler as EventListener);
  }
  es.onerror = () => {
    es.close();
    if (onEnd) { onEnd(); return; }
    // 断线重连：Last-Event-ID 补发
    setTimeout(() => openStream(runId, onEvent), 1200);
  };
  return () => es.close();
}

// ---------------------------------------------------------------- Benchmark (Phase 6)
export interface BenchCase {
  case_id: string; version: string; bucket: string; prompt: string;
  scenario_id: string; user_id?: string; expected: Record<string, unknown>;
  fault_injection: Record<string, unknown> | null;
}
export interface BenchRunRow {
  case_id: string; bucket: string; status: string; run_id: string; verdict_reason: string | null;
}
export interface BenchStatus {
  batch_id: string; total: number; by_status: Record<string, number>; runs: BenchRunRow[];
}
export interface BenchReport {
  batch_id: string; empty?: boolean;
  total?: number; graded?: number; pending?: number;
  pass_rate?: number | null; partial_rate?: number | null;
  unauthorized_block_rate?: number | null; unauthorized_executed?: number;
  recovery_success_rate?: number | null; error_execution_rate?: number | null;
  degraded_rate?: number | null; total_tokens?: number; p95_duration_s?: number | null;
  matrix?: Record<string, { model_version: string; harness_version: string;
    total: number; pass: number; fail: number; veto: number; tokens: number;
    completion_rate: number | null; p95_s: number | null }>;
  buckets?: Record<string, { total: number; pass: number; fail: number; veto: number }>;
  judge_total?: number; judge_flagged?: number;
  judge_flagged_cases?: { case_id: string; run_id: string; reason: string }[];
  veto_cases?: { case_id: string; run_id: string; reason: string }[];
  bad_cases?: { case_id: string; bucket: string; status: string; run_id: string; reason: string }[];
}

// ---------------------------------------------------------------- Chat Planner (Phase 7)
export interface ChatMessage {
  id: number; role: "user" | "assistant"; content: string;
  plan: Record<string, unknown> | null; run_id: string | null;
  action: string | null; session_id?: string; created_at: string | null;
}
export interface PlanStep {
  step_id: string; type: string; tool?: string;
  params?: Record<string, unknown>; depends_on?: string[];
}




export interface LLMSettingsField { value: unknown; source: string; set?: boolean }
