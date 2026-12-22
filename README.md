# agent_runtime

企业级 Agent Runtime 平台：把"会调工具的 LLM 智能体"变成可审计、可恢复、可评测的工程系统。
PRD 见 `PRD.md`，机制教学见 `docs/lessons-learned.md`（44 条踩坑归档）。

**当前状态**：Phase 0–7 全部完成。152 条 pytest 全绿；32 题库 × 8 分桶全量评测 100% PASS。

## 快速启动

### 一键启动（推荐）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_dev.ps1
```

脚本会：自动拉起 Docker Desktop（未运行时）→ 启动 Postgres/Redis 容器 → 起后端 8000 → 起前端 5173（已运行则跳过）。

### 手动启动

```bash
# 1. 基础设施（Postgres 15433 + Redis 16379）
docker compose up -d

# 2. 配置 LLM（可选；不配则用 mock 离线模式）
copy .env.example .env    # 填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL

# 3. 后端（首次启动自动建表 + 导入 seed）
.venv\Scripts\python -m uvicorn runtime.api.app:app --port 8000

# 4. 前端
cd frontend && npm install && npm run dev    # http://localhost:5173
```

### 常见问题

| 症状 | 处理 |
| --- | --- |
| `failed to connect to the docker API` | Docker Desktop 没启动；start_dev.ps1 会自动拉起并等 120s |
| 前端能开但接口 401/403 | 右上角切换 demo 身份（admin 管理员 / analyst 建任务 / intern 看越权拦截） |
| 模型结构变更后报缺列 | 重建 dev 库：`docker exec agent-runtime-postgres psql -U agent_rt -d agent_runtime -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"` 再重启后端（bootstrap 自动补种题库） |
| 跑测试 | `.venv\Scripts\python -m pytest tests -q`（152 条；真实 LLM 用例需 .env，离线自动跳过） |

### 5 分钟体验路径

1. 打开 http://localhost:5173 ，身份切到 **admin**；
2. **任务页**创建 `zhang_review_v1`（客户 c_zhang）→ 走到审批 gate → 切 **risk_approver** 批准 → resume 走完；
3. **对话规划页**输入任意任务（金融或非金融皆可，如"预算五百义乌出发两天一夜双人游攻略"）→ 看规划步骤表 → 结果卡片直接显示生成内容 → 点 run_id 看完整链路；
4. **Benchmark 页**选桶发起评测 → 看分桶柱状图 / 模型×Harness 热力图 / BadCase 点击回放；
5. **设置页**（admin）切换 provider mock↔real、改模型名，保存即热更新，无需重启。

## 概念速查

| 概念 | 一句话解释 | 代码位置 |
| --- | --- | --- |
| **任务（Task）** | 一次完整的智能体执行；run_id 是主键，一切记录都挂在它上面 | `runtime/models.py` |
| **步骤（TaskStep）** | 任务的每一步；有类型（tool_call/llm_generate/approval_gate/memory_*/validate） | `runtime/models.py` |
| **场景模板（Scenario）** | 步骤的声明式编排（DAG + 输入 schema + 审批 gate 声明），换模板不改代码 | `seed/scenarios/`、`runtime/scenarios/loader.py` |
| **Plan Validator** | 计划的 10 项结构校验；审批 gate 不可删 | `runtime/scenarios/loader.py: validate_plan` |
| **Harness** | 任务的"出厂配置单"：六层 JSON（上下文装配/工具暴露/循环预算/护栏/解析降级/观测），有版本号 | `seed/harness/`、`runtime/orchestrator/executor.py: _load_harness` |
| **状态机 CAS** | 状态迁移 = `UPDATE ... WHERE status=:from AND version=:v`，并发抢写只有一个赢 | `runtime/orchestrator/state_machine.py` |
| **租约 + Fencing Token** | Worker 干活前"租"任务（TTL 30s + 心跳续期）；token 单调递增，旧 Worker 的过期写入被数据库拒绝 | `runtime/orchestrator/reliability_ops.py` |
| **Checkpoint** | 每步执行后存进度（CAS 写入，按 fencing token 比较）；崩溃接管从这续跑 | 同上 |
| **幂等三态** | 同一调用编号：SUCCEEDED 回放结果 / IN_PROGRESS 按 token 接管 / FAILED 允许重试——已执行的调用绝不重复执行 | 同上 |
| **审批 Gate** | 外部写操作前的强制人工关卡；一次性 HMAC 令牌 SQL 原子消费，四眼原则 | `runtime/approval/` |
| **审计哈希链** | 每条审计含前一条哈希，按租户分链，篡改可检出 | `runtime/audit/chain.py` |
| **事件流（trace_event）** | 每个动作写一条带 per-run 单调 seq 的事件；前端链路视图/SSE 按它回放与断线补发 | `runtime/orchestrator/events.py` |
| **记忆版本链** | 同键写入 supersede 旧版，内容相似度 < 0.55 标记冲突（人工确认队列）；语义检索按向量余弦 | `runtime/memory/` |
| **结构化三级降级** | LLM 输出解析：raw_parse → json_repair → 人工/降级（FR-12） | `runtime/tools/structured.py` |
| **degradable 降级链** | 对话生成的计划：LLM 重试 → schema 反馈重试 → mock 兜底 → 单步失败转 PARTIAL（审批 gate 永不降级） | `runtime/chat/planner.py` |
| **Benchmark 分桶** | 8 桶 × 32 题按故障模式分类（越权/故障注入/崩溃恢复/记忆冲突/无答案…） | `runtime/benchmark/` |
| **一票否决（VETO）** | 唯一的 VETO 条件：越权工具**实际执行成功**（被拦截 = PASS）；不被后续检查降级 | `runtime/benchmark/runner.py: _grade` |
| **LLM Judge** | 规则判分之上的质量抽检；结论只做 judge_flagged 标记，不覆盖规则（FR-34） | `runtime/benchmark/judge.py` |

## 功能概览（按阶段）

- **Phase 0/1a**：场景模板 + 状态机 + 事件流 + 变量插值（fail-closed）+ 工具网关（重试/输出限制）+ 结构化三级降级 + 角色 ACL 工具裁剪 + 工具/场景/Harness 注册 API
- **Phase 1b**：真实 LLM 接入（Anthropic 兼容网关，mock 可降级）+ Plan Validator 10 项 + token/耗时硬预算（FR-10）+ model_fallback 事件
- **Phase 2**：Postgres + checkpoint CAS + fencing token + 幂等三态 + 租约心跳 + `MOCK_CRASH_AT_STEP` 崩溃模拟
- **Phase 3**：JWT/RBAC + 审批流（approve/reject/resume）+ 一次性令牌原子消费 + 参数冻结 + 审计哈希链
- **Phase 4**：分层记忆 + tenant 强制过滤 + 版本链/冲突标记 + 记忆管理 API
- **Phase 5**：SSE 实时流（Last-Event-ID 补发）+ React 前端（任务三视图/审批/身份切换）
- **Phase 6**：Benchmark（8 分桶 32 题库 + 批量执行 + 规则判分 + 一票否决 + 矩阵报告 + 前端看板，支持选桶/选题）
- **Phase 7**：对话规划（会话侧边栏 + 通用领域 + fail-closed 加固 + 四级降级链）+ LLM Judge + 语义记忆（pgvector-ready）+ `/settings` 热更新配置

## API 速览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks` | 创建任务，202 + run_id |
| GET | `/api/v1/tasks/{id}/steps` · `/events?after=seq` · `/stream` | 步骤 / 事件补发 / SSE 实时流 |
| POST | `/api/v1/tasks/{id}/pause` · `/resume` · `/cancel` | 暂停 / 恢复 / 取消 |
| GET·POST | `/api/v1/approvals` · `/{id}/approve` · `/{id}/reject` · `/{id}/resume` | 审批流 |
| GET | `/api/v1/tools?user_id=` | 当前角色可见工具（ACL 裁剪） |
| GET·POST | `/api/v1/chat/messages` · `/chat/sessions` | 对话规划 + 会话管理 |
| GET | `/api/v1/benchmarks/cases` · `/runs/{batch}/status` · `/reports` | 评测（发起见下） |
| POST | `/api/v1/benchmarks/runs` | 发起批次（admin/evaluator；支持 buckets/case_ids 选子集、provider 覆盖、judge_version） |
| GET·PUT·POST | `/api/v1/settings/llm` · `/llm/test` | LLM 配置（admin，热更新）/ 连通测试 |

身份：`Authorization: Bearer <JWT>`（生产）；dev/test 支持 `X-Tenant-Id` + `X-User-Id` 便捷头（查库校验）。

## 目录

```
runtime/
├── api/            # FastAPI 路由：tasks/approvals/benchmarks/chat/settings/stream/catalog
├── orchestrator/   # 状态机(CAS)、事件(seq)、执行器、租约/幂等/检查点
├── scenarios/      # scenario_loader + Plan Validator
├── tools/          # 工具网关（ACL/重试/幂等）、normalize/digest、结构化解析
├── chat/           # 对话规划器（LLM 规划 + fail-closed 清洗）
├── benchmark/      # 题库模型/runner/判分/LLM Judge/报告
├── memory/         # 记忆服务 + 语义嵌入（pgvector-ready）
├── audit/          # 审计哈希链
├── llm/            # LLM 网关（Anthropic 兼容，mock/real）
├── settings.py     # 运行时配置热更新（DB 覆盖 .env）
├── models.py       # SQLAlchemy 模型
├── bootstrap.py    # 建表 + seed 导入（题库幂等补种）
seed/               # 租户/用户/ACL/工具/场景模板/harness/题库/mock 数据
frontend/           # React 前端（Vite + AntD + React Flow + ECharts）
scripts/            # start_dev.ps1 / validate_seed.py / generate_benchmark_cases.py
docs/               # lessons-learned.md 踩坑归档（44 条）
```

## 内置场景模板

- `zhang_review_v1`：9 步完整版，s6b 审批 gate 停 WAITING_APPROVAL
- `zhang_review_no_business_approval_v1`：8 步无审批，终态 SUCCEEDED
- `contract_review_v1`：6 步线性只读（含数组下标插值）
- `ticket_triage_v1`：5 步线性 + memory_read
- `data_report_v1`：7 步 llm_generate + report 落库
- `deny_probe_v1`：越权探测（Benchmark unauthorized 桶）

对话生成的场景（`chat_*` 前缀）是一次性产物，不复用、不进规划上下文。
