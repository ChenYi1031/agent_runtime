# agent_runtime

企业级 Agent Runtime 平台（PRD 见 `PRD.md`）。

## 当前进度：Phase 4 + 5 已完成（含前端）

Phase 4：分层记忆（entity+attribute 主键 / superseded_by 版本链 / 冲突标记人工队列）
+ tenant 强制过滤 + 记忆管理 API（列表/新增/编辑/失效/历史）+ 任务间记忆复用。

Phase 5：SSE 实时流（Last-Event-ID exclusive 补发，run+tenant 不串）
+ **React 前端**（`frontend/`，Vite + AntD + React Flow + Zustand）：
任务列表、任务详情三视图（React Flow 步骤图 / 链路视图 / SSE Trace 时间线）、
创建任务、审批交互（批准并恢复/拒绝）、身份切换（demo 便捷头）。

### 一键启动

```bash
docker compose up -d                                        # Postgres 15433 + Redis 16379
.venv\Scripts\python -m uvicorn runtime.api.app:app --port 8000   # 后端
cd frontend && npm run dev                                  # 前端 http://localhost:5173
```

Phase 7：**对话规划 + LLM Judge + 语义记忆（pgvector-ready）**
- `/settings`：LLM 接入可视化配置（仅 admin）——provider/网关/密钥/模型/超时/嵌入维度，
  DB 存储**保存即热更新**（优先于 .env），带连通测试按钮。
- `/chat`：会话侧边栏（多会话管理）+ 自然语言描述任务 → LLM 规划（映射内置场景或动态生成多步计划）→ fail-closed 加固
  （只许注册工具/外部写自动前置审批 gate/gate 缺 role 补 approver/计划校验不过不执行）→ 创建任务，
  前端可看规划步骤表并点击 run_id 回放完整链路；LLM 不可用自动重试+降级关键词路由（失败原因透出）。
支持不限领域的通用任务（旅游攻略/写作/总结等纯 llm_generate 计划），degradable 链路：单步失败
自动重试→schema 反馈重试→mock 兜底→PARTIAL_SUCCEEDED，不拖垮整链。
- LLM Judge（FR-34）：`POST /benchmarks/runs` 传 `judge_version` 启用质量抽检，
  结论只做 `judge_flagged` 标记（规则 PASS 但质量不足），不覆盖 fail-closed 规则判分。
- 语义记忆：Memory.embedding（hashing 嵌入，CJK bigram）+ `search_memories(semantic=...)`
  余弦排序；接口与 pgvector 对齐，切扩展时调用方零改动。

Phase 6：**Benchmark（FR-32~36）**——32 条题库 × 8 分桶（normal/multi_step/no_answer/tool_failure/
unauthorized/memory_conflict/recovery/partial），批量执行复用真实执行器（可覆盖 LLM provider），
规则判分（终态/错误码/keywords/幂等无重复/版本链冲突），**一票否决仅"越权工具实际执行成功"**
（拦截成功只算 PASS，FR-36）。报告聚合 pass_rate/越权拦截率/恢复成功率/降级率/P95/token 总量
+ 模型×Harness 矩阵 + 分桶柱状 + BadCase 回放；前端 `/benchmark` 看板（ECharts 热力图）。
API：`GET /benchmarks/cases`、`POST /benchmarks/runs`（admin/evaluator，支持
`buckets`/`case_ids` 选子集）、`GET /benchmarks/runs/{batch}/status`、
`GET /benchmarks/reports?batch_id=`（租户隔离）。

Phase 3：JWT/RBAC（Bearer + dev/test 便捷头）+ 审批单/审批流（approve/reject/resume）
+ 一次性短时令牌（SQL 原子消费，四眼/角色/摘要全在 WHERE）+ 参数冻结
+ 审计 hash chain（按 tenant 分链，FOR UPDATE，篡改可检出）+ 报告 finalize 分支校验。

Phase 2：**Postgres 16（docker compose，端口 15433/16379）** + checkpoint CAS + fencing token
+ 幂等三态（SUCCEEDED 回放 / IN_PROGRESS 占位接管 / FAILED 重试）+ 租约心跳（TTL 30s 可配）
+ `MOCK_CRASH_AT_STEP` 崩溃模拟——kill Worker 后新 Worker 续跑，已完成工具不重复执行。

Phase 1b：真实 LLM 接入（Anthropic 兼容网关 + GLM-5.3-Flash，mock 可降级）
+ Plan Validator 10 项校验（gate 不可删）+ token/耗时硬预算（FR-10）+ model_fallback 事件。

Phase 0/1a：通用场景模板加载 + 状态机 + 事件流 + mock deny + pause/resume/cancel
+ 变量插值（fail-closed/数组下标）+ 工具网关（重试/输出限制）+ 结构化输出三级降级
+ 角色裁剪工具列表/工具注册/场景/Harness 配置 API + 5 个内置模板。

配置：复制 `.env.example` 为 `.env` 填入网关地址/密钥/模型名（不进仓库）。
`LLM_PROVIDER=mock` 时 llm_generate 走确定性 mock 生成器（离线测试默认）。

数据库：
```bash
docker compose up -d        # postgres 15433 + redis 16379
# 模型结构变更后重建 dev 库（create_all 不做迁移）：
docker exec agent-runtime-postgres psql -U agent_rt -d agent_runtime -c \
  "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" && python -c "from runtime.bootstrap import run_bootstrap; run_bootstrap()"
```
详细开发基线见 `PRD.md`，踩坑归档见 `docs/lessons-learned.md`。

## 快速开始

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt   # Windows
# Linux/Mac: .venv/bin/python -m pip install -r requirements.txt

# 校验 seed 数据
.venv\Scripts\python scripts\validate_seed.py

# 启动（首次启动自动建表并导入 seed）
.venv\Scripts\uvicorn runtime.api.app:app --reload --port 8000

# 运行测试（152 条；真实 LLM 测试需 .env，离线自动跳过）
.venv\Scripts\python -m pytest tests -q
```

## Phase 0 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks` | 创建任务，202 + run_id，初始 PENDING |
| GET | `/api/v1/tasks` | 任务列表（tenant 过滤/分页） |
| GET | `/api/v1/tasks/{id}` | 任务详情 |
| GET | `/api/v1/tasks/{id}/steps` | 步骤列表 |
| GET | `/api/v1/tasks/{id}/events?after=seq` | 事件补发（seq exclusive） |
| POST | `/api/v1/tasks/{id}/pause` | 暂停（step 边界生效） |
| POST | `/api/v1/tasks/{id}/resume` | 恢复；WAITING_APPROVAL 返回 409 |
| POST | `/api/v1/tasks/{id}/cancel` | 取消 |

租户上下文：`X-Tenant-Id` header（dev/test 生效，缺省 t1）。

## 目录

```
runtime/
├── api/            # FastAPI 路由 + 租户上下文
├── orchestrator/   # 状态机(CAS)、事件(seq)、步进执行器
├── scenarios/      # scenario_loader + 计划校验
├── tools/          # normalize_args/digest、ACL、工具网关(mock)
├── models.py       # SQLAlchemy 模型（SQLite Phase 0，Postgres-ready）
├── bootstrap.py    # 建表 + seed 导入
seed/               # 租户/用户/客户/ACL/工具/场景模板/mock 数据
scripts/            # validate_seed.py / generate_mock_data.py
docs/               # 踩坑归档
```

## 内置场景（Phase 0+1a）

- `zhang_review_no_business_approval_v1`：8 步无审批，终态 SUCCEEDED，报告 final/executed=false
- `zhang_review_v1`：9 步完整版，s6b 审批 gate 停 WAITING_APPROVAL（审批流 Phase 3）
- `contract_review_v1`：6 步线性只读（含数组下标插值）
- `ticket_triage_v1`：5 步线性 + memory_read
- `data_report_v1`：7 步 llm_generate + report 落库

## Phase 1a 新增 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/tools?user_id=` | 当前角色可见工具（ACL 裁剪，deny 不暴露） |
| POST | `/api/v1/tools/register` | 注册工具版本（admin） |
| GET | `/api/v1/scenarios` | 场景模板列表 |
| GET | `/api/v1/harness/configs` | Harness 配置列表 |
| POST | `/api/v1/harness/configs` | 新建 Harness 版本（admin） |
