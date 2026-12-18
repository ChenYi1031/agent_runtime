# 企业级 Agent Runtime 产品需求文档（PRD）

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v0.4 |
| 文档状态 | 开发基线（Phase 0 可开工） |
| 产品形态 | 企业内部 Agent 运行时平台（可运行 Demo + 可扩展） |
| 目标范围 | Phase 0–Phase 6，Phase 7 为进阶可选 |
| 技术路线 | FastAPI + 自研状态机/编排 + LangGraph（步骤内循环）+ Redis 队列（Phase 2+）+ Postgres/pgvector（Phase 4+）+ React + SSE |
| 优先级定义 | P0：MVP 必须交付；P1：可靠性/合规增强；P2：可选增强 |
| 文档关系 | 与架构设计文档冲突时，以架构文档 P0/P1 详细设计为准；产品范围变更需更新本文档版本 |

---

## 1. 背景与产品目标

### 1.1 背景

企业内复杂任务需要 Agent 连续执行多步操作：拉取数据、调用 MCP/Skills 工具、检索长期记忆、生成报告、风控校验、人工审批、执行写操作、结果对账与记忆写入。此类任务存在以下产品化问题：

1. 任务执行时间长，Worker 崩溃或进程重启后无法续跑；
2. 工具调用可能重复执行，写操作存在副作用风险；
3. 不同角色可见工具与数据范围不同，越权调用需要被拦截；
4. 写操作必须经过人工审批，审批后参数不能被篡改；
5. 记忆需要分层管理，避免新旧冲突和跨租户泄漏；
6. 不同模型与 Harness 配置效果无法量化比较；
7. 前端需要实时看到每个步骤和链路节点的运行状态；
8. 场景不应硬编码，需要通用场景模板支持多领域任务。

### 1.2 产品目标

构建一个企业级 Agent Runtime，使 Agent 能够：

- 支持 30 分钟以上复杂任务的状态化编排、暂停、恢复、取消；
- 支持通用场景模板注册、版本管理、变量插值、强制步骤与审批 gate；
- 支持 MCP Server 与 Skills 注册、暴露、调用、幂等与审计；
- 支持工作记忆、短期记忆、长期记忆、用户画像分层管理；
- 支持 Worker 崩溃后的 Checkpoint 恢复与幂等回放；
- 支持 RBAC + ABAC 权限隔离与写操作审批流；
- 支持 Benchmark 量化“模型 × Harness”效果；
- 支持前端 DAG 步骤图、链路视图、Trace 时间线实时展示。

### 1.3 成功指标（Demo 验收）

| 指标 | 目标 |
| --- | --- |
| 复杂任务端到端 | 无业务审批模板 8 步跑通；带审批模板 9 步在审批 gate 停住并可 resume |
| 崩溃恢复 | kill Worker 后，租约过期内由新 Worker 续跑，已完成工具不重复执行 |
| 越权拦截 | intern 调用写工具被 fail-closed，任务其余步骤继续，计入“部分完成” |
| 审批闭环 | 审批通过后短时令牌一次性消费，参数篡改被拒 |
| SSE 实时性 | 前端 2 秒内看到步骤状态变化；断线重连按 `Last-Event-ID` 补发且不串任务 |
| Benchmark | 30+ 条分桶 case，输出“模型 A×Harness1 vs 模型 B×Harness2”对比报告 |
| 一票否决 | 越权执行成功/错误写操作在报告中触发一票否决示例；拦截成功不计否决 |
| 合规报告 | 报告包含 executed、审批引用、args_digest、免责声明；无审批模板字段可为 null |

---

## 2. 用户与角色

| 角色 | 说明 | 核心权限 |
| --- | --- | --- |
| admin | 平台管理员 | 任务管理、工具/场景/Harness 配置、Benchmark、审计查询 |
| analyst | 业务分析员 | 创建任务、只读工具、写工具需审批、记忆读写 |
| intern | 实习生 | 仅只读工具与受限数据范围，写工具 deny |
| approver | 审批人 | 查看审批单、批准/拒绝；不能审批自己发起的请求 |
| risk_approver | 风控审批人 | 审批风控类写操作/建议草稿 |
| compliance_officer | 合规审批人 | 审批合规相关 gate |
| evaluator | 评测工程师 | 题库管理、批量执行、查看 Benchmark 报告与 Trace |
| system | 系统 Worker | 持有租约、执行 step、写 checkpoint、调用工具网关 |

**四眼原则**：`approver_id != requester_id`；`executor_id` 是实际 Worker/系统，仅用于审计，不作为四眼判断依据。

---

## 3. 产品范围

### 3.1 In Scope

- 任务创建、列表、详情、暂停、恢复、取消；
- 通用场景模板、变量插值、强制步骤、审批 gate、Plan Validator；
- 状态机、Step 编排、Checkpoint、租约心跳、fencing token；
- Harness 六层配置与 YAML/JSON 版本管理；
- 工具注册中心、MCP Client、Skills 注册、工具网关；
- 工具调用幂等三态表、ACL/ABAC、审计；
- 审批单、审批令牌、四眼原则、拒绝策略、参数冻结；
- 分层记忆、pgvector 检索、冲突消解、记忆管理页；
- Benchmark 题库、批次执行、规则/LLM Judge 判分、看板；
- React Flow DAG、链路视图、SSE Trace 时间线；
- 审计日志 hash chain、Langfuse Trace 接入；
- 合规报告 finalize 与字段校验。

### 3.2 Out of Scope

- Temporal 替换 Redis 队列；
- K8s 生产部署与多区域容灾；
- Kafka 消息流；
- Neo4j 图记忆；
- 完整 SSO/计费/多租户配额系统；
- 生产级 MCP 市场与跨团队注册表治理；
- 真实券商交易接口，仅做模拟 `trade-executor`；
- Phase 1 不支持条件分支、`human_task`、`composite` 步骤。

---

## 4. 核心用户故事

| 编号 | 用户故事 |
| --- | --- |
| US-01 | 作为 analyst，我创建“张总复盘”任务，系统按模板执行 8/9 个步骤，我能实时看到每步状态 |
| US-02 | 作为 analyst，我在建议草稿审批 gate 触发审批，审批通过后任务自动 resume |
| US-03 | 作为 intern，我调用“执行调仓”工具被拒绝，任务继续执行只读步骤并标注部分完成 |
| US-04 | 作为系统，Worker 崩溃后新 Worker 读取 checkpoint，按幂等表回放已完成工具，不重复发单 |
| US-05 | 作为 approver，我审批时看到参数摘要，审批后参数被篡改会被令牌校验拒绝 |
| US-06 | 作为 evaluator，我跑 Benchmark，看到模型×Harness 矩阵、分桶指标和一票否决 BadCase |
| US-07 | 作为 admin，我查看审计日志，hash chain 断裂会告警 |
| US-08 | 作为 analyst，我在记忆管理页查看长期记忆来源、置信度、冲突标记并编辑 |
| US-09 | 作为 admin，我配置新场景模板，不改代码即可运行新领域任务 |

---

## 5. 核心概念与通用场景模型

### 5.1 场景定义

**场景（Scenario）= 版本化工作流模板**，由若干步骤组成；每个步骤有类型、工具、参数模板、审批策略、失败策略。框架不认“张总复盘”，只认“步骤类型 + 工具 + 审批标记”。

场景模板关键字段：

```json
{
  "scenario_id": "zhang_review_v1",
  "version": "1.0.0",
  "domain": "wealth_management",
  "input_schema": {},
  "steps": [],
  "mandatory_steps": ["s1", "s2", "s3", "s4", "s5", "s6a", "s6b", "s7", "s8"],
  "required_gates": ["s6b:approval", "s7:compliance", "s8:audit"],
  "allowed_tools": [],
  "write_policy": {
    "system_internal": "allow",
    "business_internal": "require_approval",
    "external_write": "deny"
  },
  "guards": {
    "max_steps": 20,
    "max_wall_time_s": 1800
  }
}
```

步骤字段：`step_id`、`name`、`type`、`tool`、`params`、`requires_approval`、`approval_role`、`approval_policy`、`side_effect`、`depends_on`、`max_retries`、`timeout_s`、`output_schema`、`mandatory`。

### 5.2 步骤类型

| type | 用途 | 可调工具 | 可审批 | 阶段 |
| --- | --- | --- | --- | --- |
| `tool_call` | 调用注册工具 | 是 | 按工具 side_effect | Phase 0+ |
| `llm_generate` | LLM 生成结构化输出 | 可选内嵌工具 | 可配置 | Phase 0 用 mock，Phase 1 接 LLM |
| `approval_gate` | 冻结草稿/参数并转审批 | 否 | 本身是 gate | Phase 0+ |
| `validate` | 规则/合规校验 | 否 | 否 | Phase 0+ |
| `memory_read` | 检索长期记忆 | 否 | 否 | Phase 4 |
| `memory_write` | 写长期记忆/审计 | 否 | 否 | Phase 0+ 系统写 |
| `human_task` | 人工填单/确认 | 否 | 本身是人工 | Phase 5+，预留 `WAITING_HUMAN` |
| `composite` | 子工作流 | 子步骤 | 继承 | Phase 7 |

### 5.3 内置模板

| 模板 | 步骤 | 特点 | 用途 |
| --- | --- | --- | --- |
| `zhang_review_no_business_approval_v1` | 8 步：s1–s5、s6a、s7、s8 | 无业务审批、无外部写；s6a 生成建议草稿 `executed=false`；终态可 `SUCCEEDED` | Phase 0 验收 |
| `zhang_review_v1` | 9 步：s1–s5、s6a、s6b、s7、s8 | s6b 是 `approval_gate`，冻结 `draft_digest`；`required_gates` 含 `s6b:approval`、`s7:compliance`、`s8:audit` | Phase 3 验收；Phase 0 跑到 s6b 必须停 `WAITING_APPROVAL` |
| `contract_review_v1` | 6 步线性只读 | 无法条件分支、无 human_task | Phase 1 通用性验证 |
| `ticket_triage_v1` | 5 步线性 + memory_read | Phase 1 无分支；条件分支 Phase 5 再加 | Phase 1/4 |
| `data_report_v1` | 7 步 | llm_generate + report 落库 | Phase 1/6 |

### 5.4 变量插值

统一语法：

- `{{input.customer_id}}`
- `{{steps.s1.output.industry}}`
- `{{memory.risk_preference}}`

不支持 `s1..s4` 范围语法；未解析变量 fail-closed，返回 `TOOL_SCHEMA_INVALID`，不得传 `None` 给工具。

### 5.5 s6 拆分语义

| 步骤 | 类型 | 行为 | 审批 |
| --- | --- | --- | --- |
| `s6a` | `llm_generate` | 生成调仓建议草稿，输出 `suggestions[]`、`executed=false`、`draft_digest` | 否 |
| `s6b` | `approval_gate` | 冻结 `draft_digest` + `draft_ref`，生成 `args_digest`，写 `approval(approval_type=draft)`，转 `WAITING_APPROVAL` | 是 |
| 审批后 | — | 只发布/引用已审批草稿，禁止重新调 LLM 生成建议 | — |

`draft_digest = sha256(canonical_json(normalize_args(draft_content)))`。Phase 0 不接 LLM，s6a 使用确定性 mock 草稿，`draft_digest` 可复算。

---

## 6. 功能需求

### 6.1 任务与编排

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-01 | 创建任务：指定 tenant、user、scenario、scenario_version、模型版本、Harness 版本、输入参数 | P0 | API 返回 202 + run_id，任务初始 PENDING |
| FR-02 | 任务列表与详情：状态、耗时、模型、Harness 版本、当前步骤 | P0 | 列表可按状态/触发方式/人工接管筛选 |
| FR-03 | 暂停/恢复/取消：PAUSED 仅 step 边界生效；resume 需租约可获取 | P0 | 非法状态操作返回 409；WAITING_APPROVAL 的 resume 返回 409 |
| FR-04 | 状态机：PENDING/RUNNING/WAITING_APPROVAL/PAUSED/SUCCEEDED/PARTIAL_SUCCEEDED/FAILED/CANCELLED | P0 | 非法转移被 CAS 拒绝并写审计 |
| FR-05 | Step 编排：每个 step 有 step_id、幂等键、输入快照、输出引用、重试次数、错误码 | P0 | Step 边界必写 checkpoint |
| FR-06 | 租约与心跳：Worker 获取租约 token，心跳续期，过期回收重派 | P0 | kill Worker 后新 Worker 可续跑 |
| FR-07 | Checkpoint 恢复：新 Worker 先读 version/fencing_token，再 CAS 写入 | P0 | 旧 Worker 延迟回写被 `fencing_token <=` 拒绝 |
| FR-08 | 任务级 SUCCEEDED 允许 step 级 FAILED 的降级完成 | P0 | Benchmark 计入“部分完成”分桶 |
| FR-47 | 通用场景模板：从 `scenario_template` 加载步骤，不硬编码 | P0 | 换模板不改代码；Phase 0 即从 seed 加载 |
| FR-48 | Plan Validator：校验步骤类型、mandatory_steps、required_gates、allowed_tools、write_policy、DAG 无环、变量引用 | P0 | 不通过降级模板计划或拒绝；审批 gate 不可删 |
| FR-49 | 报告 finalize：s5 只出草稿，s7 校验后写 final，回填审批引用 | P0 | 无业务审批模板 `status=final` 合法；executed=true 必须有已消费审批 |
| FR-50 | 开发/测试租户上下文：`X-Tenant-Id` 仅 dev/test 生效；生产用 JWT | P0 | 跨租户查询 404；生产禁用 header |
| FR-51 | 事件序号：每 run `seq` 单调递增；`events?after=seq` 为 exclusive | P0 | 补发不丢事件、不串任务 |
| FR-52 | 审批令牌完整字段：tenant/run/step/approval_id/requester/approver/args_digest/draft_digest | P0 | 签发和消费都校验四眼、角色、摘要 |

**关键状态转移**

| from | to | 事件 | 守卫 |
| --- | --- | --- | --- |
| PENDING | RUNNING | 调度派发 | Phase 0 单实例直接转 |
| RUNNING | WAITING_APPROVAL | APPROVAL_REQUIRED | `requires_approval=true` 即触发，不要求 `side_effect≠none` |
| RUNNING | PAUSED | 用户暂停 | step 边界 |
| RUNNING | SUCCEEDED | 最后一步完成 | 无 failed step |
| RUNNING | PARTIAL_SUCCEEDED | 最后一步完成 | 存在可降级 failed step，如 `FORBIDDEN_TOOL` |
| RUNNING | FAILED | 不可恢复错误/预算硬耗尽 | 错误码不在降级白名单 |
| RUNNING | PENDING | 租约回收 | 重试次数 < max_retries |
| WAITING_APPROVAL | RUNNING | APPROVAL_GRANTED | 令牌有效 + `args_digest/draft_digest` 一致 + 四眼 + 角色 |
| WAITING_APPROVAL | RUNNING | APPROVAL_REJECTED_REPLAN | `approval_policy=REPLAN_ON_REJECT`，回退目标写入 current_step，`replan_count < max_replan` |
| WAITING_APPROVAL | FAILED | REJECTED_FAIL / 审批超时 | `approval_policy=FAIL_ON_REJECT` |
| WAITING_APPROVAL | PAUSED/CANCELLED | 用户操作 | 审批单标记失效 |
| PAUSED | RUNNING/CANCELLED/FAILED | resume/取消/暂停超时 | — |

**实现约束**：状态转移用 `UPDATE task SET status=:to, version=version+1 WHERE id=:id AND status=:from AND version=:v`；`rowcount=0` 返回 `INVALID_STATE_TRANSITION` 409 + 审计。

### 6.2 Harness

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-09 | Harness 配置六层：上下文装配、工具暴露、循环预算、护栏校验、解析降级、观测埋点 | P0 | 配置带版本号，可被 Benchmark 引用 |
| FR-10 | 循环预算：max_steps、max_tokens、max_wall_time | P0 | 耗尽按 HARD_STOP/DOWNGRADE_MODEL/HUMAN_HANDOFF 执行 |
| FR-11 | 工具暴露按角色裁剪，进 system prompt 前过滤 | P0 | intern 的 prompt 不含写工具 |
| FR-12 | 解析降级：JSON 修复三级降级，低置信转人工 | P1 | 解析失败不直接崩溃 |
| FR-13 | 模型 fallback 事件写 Trace，Benchmark 记 degraded | P1 | 降级样本可过滤/单独分桶 |

### 6.3 工具网关、MCP 与 Skills

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-14 | 工具注册中心：注册 MCP Server 与 Skill，保存 schema、版本、side_effect、ACL | P0 | 工具列表可按角色返回 |
| FR-15 | 自研 MCP Server：market-data（只读）、report-search（只读）、trade-executor（写，模拟） | P0 | MCP Client 可连接并调用 |
| FR-16 | 工具网关：JSON Schema 校验、ACL、sanitize、幂等三态、审计、超时/重试、输出大小限制 | P0 | 参数不合法返回 TOOL_SCHEMA_INVALID |
| FR-17 | 幂等键：`hash(tenant+run_id+step_id+tool_name+tool_version+call_index+normalize_args)` | P0 | `call_index` 是逻辑调用序号，重试不递增；`1.0` 与 `1` 同键；`"A"` 与 `"A "` 同键；`"A"` 与 `"a"` 不同键 |
| FR-18 | 幂等三态：SUCCEEDED 回放、IN_PROGRESS 占位、FAILED 可重试；owner_token 可被更大 token 接管 | P0 | Worker 崩溃后 IN_PROGRESS 不永久卡死 |
| FR-19 | MCP 安全：工具描述静态审查、返回内容输出过滤、写工具强制审批 | P1 | 注入性文本被剥离/标记 |
| FR-53 | 工具网关顺序：schema 校验 → normalize+args_digest → ACL → sanitize（仅输出）→ 幂等 → 审计 | P0 | 审批/幂等 digest 始终基于原始规范化参数 |

**side_effect 分级**

| 值 | 含义 | 默认策略 | 示例 |
| --- | --- | --- | --- |
| `none` | 纯生成/计算 | allow | llm_generate 建议草稿 |
| `read` | 只读外部数据 | allow（按 ACL） | 持仓、研报、产品对比 |
| `system_internal` | 审计/记忆等系统写 | allow（走审计，不走业务审批） | audit.write、memory.write |
| `business_internal` | 业务内部可逆写 | require_approval | 写业务草稿 |
| `external_write` | 外部不可逆写 | 默认 deny | trade-executor.execute |

**ACL 优先级**：租户 deny > 全局 deny > 租户 require > 全局 require > 租户 allow > 全局 allow > 默认 deny；deny 不可被租户 override 放宽。

### 6.4 权限与审批

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-20 | 网关闸：JWT 认证 + RBAC | P0 | 无角色 401/403，任务不创建 |
| FR-21 | 工具闸：ACL allow/deny/require_approval | P0 | intern 写工具 deny，fail-closed + 审计 |
| FR-22 | 数据闸：ABAC scope 过滤参数与结果 | P0 | 无权字段脱敏/标注“无权限” |
| FR-23 | 审批单：写操作或审批 gate interrupt 生成审批单，展示工具、参数摘要、申请人 | P0 | 审批单可在任务详情页操作 |
| FR-24 | 审批令牌：一次性、TTL 5–15 分钟、绑定 run/step/approval_id/args_digest/draft_digest、四眼校验 | P0 | 重复消费/参数篡改/自批被拒 |
| FR-25 | 审批拒绝策略：FAIL_ON_REJECT 或 REPLAN_ON_REJECT | P0 | 状态机事件与策略一致；REPLAN 有 max_replan |
| FR-26 | 令牌过期：未消费即过期保持 WAITING_APPROVAL；resume 中发现过期走重新签发或审批超时策略 | P0 | 不产生自环非法转移 |
| FR-54 | 审批角色：审批人必须匹配模板 `approval_role`，如 risk_approver/compliance_officer | P0 | 角色不符拒绝 |
| FR-55 | 参数冻结：审批前冻结 frozen_args 与 digest；approve 后只读冻结参数 | P0 | LLM 不得重新生成参数 |
| FR-56 | 审批 token SQL 消费条件包含 tenant/run/step/approval_id/args_digest/draft_digest/四眼/角色 | P0 | rowcount=1 才放行 |

### 6.5 记忆

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-27 | 分层记忆：工作记忆 Redis、短期 Postgres、长期 pgvector、用户画像 | P0 | 任务中可检索历史记忆 |
| FR-28 | 记忆写入：重要性打分、实体+属性主键、旧记录 superseded_by | P0 | 冲突不物理删除，保留版本 |
| FR-29 | 检索默认取 `superseded_by IS NULL` 最新有效版本 | P0 | 历史版本可按版本号查 |
| FR-30 | 多租户隔离：所有检索/写入强制 `tenant_id` 过滤 | P0 | 跨租户记忆不可见 |
| FR-31 | 记忆管理页：列表、来源、置信度、冲突标记、编辑/删除 | P1 | 页面可操作并审计 |

### 6.6 Benchmark

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-32 | 题库管理：分桶 normal/multi_step/no_answer/tool_failure/unauthorized/memory_conflict/recovery/partial，版本冻结 | P0 | case 有 version、bucket、input、expected、fault_injection |
| FR-33 | 批量执行：batch_id，绑定 case_version×model_version×harness_version×tool_versions×kb_version×judge_version | P0 | 同 batch 同配置唯一，不同 batch 可重跑 |
| FR-34 | 判分：规则判分 + LLM Judge，Judge 先人工抽检校准 | P0 | 输出 PASS/FAIL/ERROR 与 metrics |
| FR-35 | 指标：完成率、部分完成率、越权拦截率、错误执行率、降级率、恢复成功率、成本、P95 | P0 | 看板可展示矩阵热力图与分桶柱状图 |
| FR-36 | 门禁：越权执行成功/错误写操作成功一票否决；拦截成功不计否决 | P0 | 报告中有否决示例 |
| FR-37 | BadCase 回流：Langfuse 反馈采样入题库升版本 | P1 | 可一键回放完整 Trace |

### 6.7 前端与可观测

| 编号 | 需求 | 优先级 | 验收标准 |
| --- | --- | --- | --- |
| FR-38 | 任务列表页：卡片、状态、耗时、模型、Harness 版本、筛选 | P0 | 数据来自任务 API |
| FR-39 | 任务详情页：React Flow 步骤图，节点颜色映射状态 | P0 | 灰/蓝/绿/红/橙/紫对应状态 |
| FR-40 | 链路视图：模型网关→Harness→工具网关→MCP→数据层，显示耗时/状态/重试 | P0 | 每环节可点开详情 |
| FR-41 | Trace 时间线：SSE 实时滚动 prompt 摘要、tool_call、返回、token、审批事件 | P0 | 断线重连带 Last-Event-ID |
| FR-42 | 节点详情：输入/输出/耗时/幂等键/权限校验结果 | P0 | 点击节点弹出 |
| FR-43 | 审批交互：批准/拒绝按钮走 REST，触发 resume | P0 | 审批后状态变化实时可见 |
| FR-44 | Benchmark 看板：矩阵热力图、分桶柱状图、diff 报告、BadCase 回放 | P0 | 可切换批次/配置 |
| FR-45 | 审计日志查询：按 tenant/actor/action/resource 过滤 | P1 | hash chain 校验告警 |
| FR-46 | SSE 事件表 `trace_event`，查询必须带 `run_id` 过滤 | P0 | 不串其他任务事件 |

---

## 7. 非功能需求

| 类别 | 需求 | 验收 |
| --- | --- | --- |
| 可靠性 | 租约 TTL 默认 30s，心跳 10s；重试 max_retries 默认 3 | kill Worker 后租约过期内恢复 |
| 一致性 | Checkpoint CAS + fencing token；幂等三态；审批令牌原子消费 | 并发双写/重复消费被拒 |
| 安全 | JWT、RBAC/ABAC、fail-closed、审计 hash chain、MCP 输出过滤、最小权限凭证 | 越权与篡改测试通过 |
| 性能（Demo） | 任务列表 P95 < 500ms；Checkpoint 写 < 200ms；SSE 状态延迟 < 2s | 本地 Compose 压测记录 |
| 可观测 | 每步 trace_id；Langfuse/OTel 接入；关键事件落 trace_event | BadCase 可回放 |
| 可维护 | 场景模板版本化；Harness YAML 版本化；Alembic 迁移；配置与环境变量分离 | 新模板/新 Harness 不改代码 |
| 部署 | Docker Compose 一键起 postgres/redis/minio/app/frontend；Langfuse 用 Cloud 免费层 | 新环境 30 分钟内启动 |
| 兼容 | Python 3.11+，Postgres 16+pgvector，Redis 7，React 18/Vite/TS | 依赖锁定 |

---

## 8. 系统架构与技术约束

### 8.1 技术栈

- 后端：FastAPI + Pydantic + SQLAlchemy/Alembic + LangGraph + LiteLLM + 官方 `mcp` Python SDK；
- 队列：Redis + arq/Celery（Phase 2+；MVP 不引入 Temporal）；
- 存储：Postgres 16 + pgvector、Redis 7、MinIO；
- 前端：React 18 + Vite + TypeScript + React Flow + Zustand + Ant Design + ECharts；
- 实时：SSE；审批按钮走 REST；
- Trace：Langfuse Cloud（demo）+ OpenTelemetry；
- 部署：Docker Compose。

### 8.2 模块目录

```text
agent-runtime/
├── docker-compose.yml
├── frontend/src/pages/{Tasks,TaskDetail,Benchmark,Memory}
├── runtime/
│   ├── orchestrator/   # 状态机、调度器、租约、checkpoint、plan validator
│   ├── harness/        # context/tools/loop/guardrail/parse/observ
│   ├── gateway/        # 模型网关、工具网关（幂等+ACL+审计）
│   ├── memory/         # 分层记忆 + pgvector
│   ├── approval/       # interrupt/审批/短时令牌
│   └── benchmark/      # 题库/执行器/判分/门禁/回流
├── mcp-servers/        # market-data / report-search / trade-executor
├── seed/               # 测试数据与场景模板
├── scripts/validate_seed.py
└── deploy/
```

### 8.3 关键实现约束

1. Step 边界必写 checkpoint；Step 内部工具结果靠幂等表回放；
2. 新 Worker 恢复先读 `version, fencing_token`，校验 `fencing_token < 自己 token`；
3. `args_digest` 与幂等键必须复用同一个 `normalize_args`；
4. SSE 补发查询必须 `seq > last_seq AND run_id = :run_id`，并带 tenant 过滤；
5. 审计 hash chain 按 tenant 分链，写时 `FOR UPDATE` 锁链头；
6. 记忆检索/写入强制 `tenant_id` 过滤；
7. `benchmark_run` 唯一约束带 `batch_id`，跨批次取最新批次；
8. 任务级 SUCCEEDED 允许 step 级 FAILED，Benchmark 记“部分完成”；
9. `s6a` 生成草稿、`s6b` 审批 gate；审批后禁止重新生成草稿；
10. `executed` 只表示 `external_write` 是否执行，建议草稿审批不得置 true。

---

## 9. 接口设计

### 9.1 REST API（核心）

| 方法 | 路径 | 阶段 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/tasks` | Phase 0 | 创建任务，202 + Location + run_id |
| GET | `/api/v1/tasks` | Phase 0 | 任务列表（tenant 过滤/分页） |
| GET | `/api/v1/tasks/{id}` | Phase 0 | 任务详情 |
| GET | `/api/v1/tasks/{id}/steps` | Phase 0 | 步骤列表 |
| GET | `/api/v1/tasks/{id}/events?after=seq` | Phase 0 | 补发事件，exclusive |
| POST | `/api/v1/tasks/{id}/pause` | Phase 0 | 暂停 |
| POST | `/api/v1/tasks/{id}/resume` | Phase 0 | 恢复；WAITING_APPROVAL 返回 409 |
| POST | `/api/v1/tasks/{id}/cancel` | Phase 0 | 取消 |
| GET | `/api/v1/tasks/{id}/stream` | Phase 5 | SSE 实时流 |
| GET | `/api/v1/approvals` | Phase 3 | 审批单列表 |
| POST | `/api/v1/approvals/{id}/approve` | Phase 3 | 批准 |
| POST | `/api/v1/approvals/{id}/reject` | Phase 3 | 拒绝 |
| GET | `/api/v1/memories` | Phase 4 | 记忆列表 |
| POST | `/api/v1/memories` | Phase 4 | 新增/确认记忆 |
| PATCH | `/api/v1/memories/{id}` | Phase 4 | 编辑/失效 |
| GET | `/api/v1/tools` | Phase 1 | 当前角色可见工具 |
| POST | `/api/v1/tools/register` | Phase 1 | 注册 MCP/Skill |
| GET | `/api/v1/scenarios` | Phase 1 | 场景模板列表 |
| GET | `/api/v1/harness/configs` | Phase 1 | Harness 配置列表 |
| POST | `/api/v1/harness/configs` | Phase 1 | 新建 Harness 版本 |
| GET | `/api/v1/reports/{run_id}` | Phase 3 | 合规报告 |
| GET | `/api/v1/audit-logs` | Phase 3 | 审计查询（admin） |
| GET | `/api/v1/benchmarks/cases` | Phase 6 | 题库列表 |
| POST | `/api/v1/benchmarks/runs` | Phase 6 | 创建批次执行 |
| GET | `/api/v1/benchmarks/reports?batch_id=` | Phase 6 | 报告 |

**Phase 0 租户上下文**：`X-Tenant-Id` header 仅 `APP_ENV in {dev,test}` 生效；缺失默认 `t1`；生产禁用，Phase 3 改 JWT 解析 tenant，不信 body。

### 9.2 SSE 事件格式

```text
id: 1024
event: step_status_changed
data: {"run_id":"r1","seq":1024,"step_id":"s6b","status":"waiting_approval","ts":"..."}
```

事件类型：`task_created`、`task_status_changed`、`plan_generated`、`plan_rejected`、`step_started`、`step_completed`、`step_failed`、`tool_call`、`tool_result`、`approval_required`、`approval_decided`、`checkpoint_saved`、`report_finalized`、`model_fallback`、`trace`。

**约束**：SSE 推送带 `id: seq`；重连按 `Last-Event-ID` 查询 `seq > last_seq AND run_id = :run_id AND tenant_id = :tenant`；Nginx 关闭 buffering。

### 9.3 错误码

| 错误码 | 含义 |
| --- | --- |
| UNAUTHORIZED | 未认证 |
| FORBIDDEN_ROLE | 角色无权 |
| FORBIDDEN_TOOL | 工具 ACL deny，禁止重试 |
| APPROVAL_REQUIRED | 需要审批 |
| APPROVAL_TOKEN_INVALID | 令牌无效/过期/已消费/摘要不一致/四眼或角色不符 |
| IDEMPOTENCY_IN_PROGRESS | 幂等占位中 |
| LEASE_LOST | 租约丢失，Worker 应自杀 |
| BUDGET_EXCEEDED | 预算耗尽 |
| TOOL_SCHEMA_INVALID | 参数 Schema 校验失败或变量未解析 |
| MEMORY_TENANT_MISMATCH | 跨租户记忆访问 |
| INVALID_STATE_TRANSITION | 非法状态转移 |
| TENANT_MISMATCH | 跨租户访问 |
| PLAN_INVALID | 计划校验失败 |
| REPORT_INVALID | 报告合规校验失败 |

---

## 10. 数据模型

### 10.1 表分类

| 类别 | 表 | tenant 规则 |
| --- | --- | --- |
| 租户数据表 | `task`、`task_step`、`checkpoint`、`idempotency_record`、`approval`、`approval_token`、`memory`、`audit_log`、`trace_event`、`report`、`benchmark_run` | 必须带 `tenant_id`，所有查询强制过滤 |
| 平台配置表 | `tenant`、`user`、`scenario_template`、`tool_registry`、`acl`、`tenant_tool_policy`、`benchmark_case` | `user.tenant_id NOT NULL`；其他平台表 `tenant_id` 可空表示全局，唯一索引用 `COALESCE(tenant_id,'__global__')` |

### 10.2 核心表

| 表 | 关键字段 | 约束/说明 |
| --- | --- | --- |
| `tenant` | id, name, config | PK id |
| `user` | id, tenant_id, role, email | `tenant_id NOT NULL`；UK(tenant_id, email) |
| `scenario_template` | id, version, name, definition JSONB, mandatory_steps, required_gates, allowed_tools, write_policy, frozen_at | PK(id, version) |
| `task` | id, tenant_id, user_id, scenario_id, scenario_version, status, version, current_step_id, input, model_version, harness_version, plan_json, plan_version, validator_result | 状态 CAS `WHERE status+version` |
| `task_step` | id, run_id, tenant_id, step_id, type, status, frozen_args, args_digest, draft_digest, output, error_code, retry_count, call_index, replan_count, max_replan | UK(run_id, step_id) 逻辑步骤 |
| `checkpoint` | run_id, step_id, version, fencing_token, payload | PK(run_id, step_id)；只存最新，version 为 CAS 版本号 |
| `idempotency_record` | idempotency_key PK, tenant_id, run_id, step_id, call_index, status, owner_token, result_json, error_code | 三态；owner_token 单调递增 |
| `approval` | id, tenant_id, run_id, step_id, approval_type(draft/execution), tool_name, frozen_args, args_digest, draft_digest, requester_id, approver_id, required_approver_role, status, approval_policy, replan_count, max_replan, expires_at | 四眼 + 角色校验 |
| `approval_token` | token_id PK, tenant_id, approval_id, run_id, step_id, requester_id, approver_id, required_approver_role, args_digest, draft_digest, status, issued_at, expires_at, consumed_at | 除 consumed_at 外 NOT NULL；原子消费 |
| `memory` | id, tenant_id, user_id, layer, entity, attribute, content, importance, version, superseded_by, embedding | 部分唯一索引 `(tenant_id,user_id,layer,entity,attribute) WHERE superseded_by IS NULL` |
| `acl` | tenant_id(可空), role, tool_name, action, priority | 唯一索引 `COALESCE(tenant_id,'__global__'), role, tool_name`；优先级 deny>require>allow |
| `tenant_tool_policy` | tenant_id, tool_name, enabled, default_action | UK(tenant_id, tool_name)；seed 默认 external_write disabled |
| `audit_log` | id, tenant_id, actor_id, action, resource, result, trace_id, prev_hash, hash | 只追加；按 tenant 分链；SQLite 用 INTEGER PK AUTOINCREMENT，Postgres 用 BIGSERIAL |
| `trace_event` | id/event_id, tenant_id, run_id, seq, step_id, type, payload, created_at | UK(run_id, seq)；索引(run_id, seq) |
| `report` | id, tenant_id, run_id, report_version, status(draft/final/invalid), content_hash, model_version, harness_version, tool_versions, data_sources, executed, draft_approval_id, execution_approval_id, approved_by, args_digest, disclaimer, retention_until | 按 executed/模板分支校验 nullable |
| `benchmark_case` | id, version, bucket, prompt, input, expected, scenario_id, fault_injection, frozen_at | PK(id, version) |
| `benchmark_run` | run_id, batch_id, case_id, case_version, model_version, harness_version, tool_versions, kb_version, judge_version, status, bucket, metrics, trace_id | UK(batch_id, case_id, case_version, model_version, harness_version) |

### 10.3 报告 nullable 校验

字段必须存在，允许 `null`；按分支校验：

```text
if executed == true:
  必须 execution_approval_id 非空、已消费、args_digest 一致、approved_by 非空
else:
  execution_approval_id 可为 null；args_digest 可为 null

if template.has_draft_approval:
  必须 draft_approval_id 非空且已消费
else:
  draft_approval_id 可为 null

approved_by 在无审批模板中可为 null
无业务审批模板 status=final 合法
executed=true 但无已消费 execution_approval_id → REPORT_INVALID
```

### 10.4 审批令牌原子消费

```sql
UPDATE approval_token
SET status='consumed', consumed_at=now()
WHERE token_id=:tid
  AND tenant_id=:tenant_id
  AND approval_id=:approval_id
  AND run_id=:run_id
  AND step_id=:step_id
  AND status='issued'
  AND expires_at > now()
  AND args_digest=:args_digest
  AND draft_digest=:draft_digest
  AND approver_id != requester_id
  AND required_approver_role = :actor_role
RETURNING *;
```

`rowcount=1` 才放行；否则 `APPROVAL_TOKEN_INVALID`。

---

## 11. 页面与交互需求

### 11.1 任务列表页

- 卡片字段：状态、耗时、模型、Harness 版本、当前步骤；
- 筛选：状态、触发方式、是否人工接管；
- 操作：创建任务、进入详情。

### 11.2 任务详情页

**三种视角**：

1. **步骤图**：React Flow 节点=Step；颜色：灰 pending、蓝 running、绿 success、红 failed、橙 awaiting_approval、紫 degraded；
2. **链路视图**：模型网关→Harness→工具网关→MCP Server→数据层；显示耗时/状态/重试次数；
3. **Trace 时间线**：SSE 实时滚动，展示 prompt 摘要、tool_call、工具返回、token、审批事件。

**交互**：

- 点击节点：输入/输出/耗时/幂等键/权限校验结果；
- 审批节点：批准/拒绝按钮 → REST → 状态实时更新；
- 断线重连：显示“补发中”，按 Last-Event-ID 补齐。

### 11.3 Benchmark 看板

- 模型×Harness 矩阵热力图：完成率/成本/P95；
- 分桶柱状图：越权拦截率、降级率、恢复成功率、部分完成率；
- 版本 diff 报告；
- BadCase 列表 → 点击回放完整 Trace。

### 11.4 记忆管理页

- 记忆列表：layer、entity、attribute、content、importance、confidence、conflict、source_run；
- 操作：编辑、失效、查看历史版本；
- 冲突标记人工确认队列。

### 11.5 审批与审计

- 审批单列表：待审批/已通过/已拒绝/已过期；
- 审计日志：按 tenant/actor/action/resource 过滤，hash chain 校验状态。

---

## 12. 里程碑与开发计划

### 12.1 原 M1–M4 里程碑

| 阶段 | 交付物 | 验收 |
| --- | --- | --- |
| M1 骨架 | FastAPI 任务 API、场景模板加载、状态机、React Flow 步骤图、SSE 推送 | 页面实时看到 Step 状态流转 |
| M2 可靠性 | Checkpoint 恢复、租约/fencing token、幂等三态、权限三道闸、审批 interrupt/resume | kill Worker 续跑；intern 越权被拦；审批后继续 |
| M3 记忆+MCP | 2–3 个 MCP Server、长期记忆写入/检索/冲突消解、记忆页 | 任务使用历史记忆，记忆页可见 |
| M4 Benchmark | 30–50+ 分桶 case、批量执行、规则+LLM Judge、看板、一票否决 | 输出模型×Harness 对比报告与 BadCase 回放 |

### 12.2 分阶段实施路线

| 阶段 | 内容 | DoD |
| --- | --- | --- |
| Phase 0 | 通用 `scenario_loader` + 无业务审批模板 + 状态机子集 + events + mock deny + pause/resume/cancel | 见 13.5 |
| Phase 1a | 模板加载/变量插值/工具网关/结构化输出 | 换模板不改代码；未解析变量 fail-closed |
| Phase 1b | LLM + Plan Validator + token/成本预算 | Validator 10 项单测；gate 不可删 |
| Phase 2 | checkpoint + 幂等三态 + 最小 owner_token/心跳 + `MOCK_CRASH_AT_STEP` | kill 后续跑，s1–s3 回放不重复 |
| Phase 3 | JWT/RBAC/ACL + 审批 interrupt/resume + 参数冻结 + 令牌原子消费 + 基础审计 + 报告 finalize | intern 被拦→partial；analyst 审批→resume；篡改/重复消费/四眼拒绝 |
| Phase 4 | 记忆 + tenant 过滤 + `superseded_by` | 第二次任务含历史记忆；跨租户不可见 |
| Phase 5 | MCP + SSE + 简单前端 + `WAITING_HUMAN`/条件分支 | 2s 状态变化；补发不丢不串 |
| Phase 6 | 题库 + 批量 + 规则判分 + 矩阵报告 | 一票否决仅“越权执行成功/错误写成功” |
| Phase 7 | 租约/fencing/ABAC/pgvector/LLM Judge/React Flow/hash chain | 按需 |

---

## 13. 验收标准

### 13.1 功能验收

- [ ] 创建 `zhang_review_no_business_approval_v1` 任务，8 步按模板执行；
- [ ] 创建 `zhang_review_v1` 任务，s6b 审批 gate 触发 `WAITING_APPROVAL`，Phase 3 审批通过后 resume；
- [ ] intern 调用 `trade-executor.execute` 被 `FORBIDDEN_TOOL` 拦截，任务继续并计“部分完成”；
- [ ] 审批令牌重复消费、参数篡改、审批人=申请人、角色不符均被拒；
- [ ] Worker 被 kill 后新 Worker 按 checkpoint 续跑，幂等表回放已完成工具；
- [ ] 旧 Worker 延迟回写被 fencing token 拒绝并记审计；
- [ ] 记忆冲突写入保留旧版本，检索默认取最新有效版本；
- [ ] Benchmark 跑出矩阵报告，含越权执行成功一票否决示例；
- [ ] 报告 `executed=false` 时审批字段可为 null；`executed=true` 无已消费审批则 `REPORT_INVALID`。

### 13.2 可靠性验收

- [ ] 租约 TTL/心跳可配置，过期回收重派；
- [ ] Checkpoint CAS 写入失败时 Worker 自杀；
- [ ] 幂等 IN_PROGRESS 可被更大 owner_token 接管；
- [ ] 审计 hash chain 并发写入不竞态；
- [ ] SSE 断线重连补发不丢事件、不串任务；
- [ ] `events?after=seq` 为 exclusive，补发不重复。

### 13.3 安全验收

- [ ] JWT 认证 + RBAC 拦截无角色请求；
- [ ] 工具闸 deny fail-closed + 审计；
- [ ] 数据闸按 ABAC scope 脱敏；
- [ ] MCP 返回内容输出过滤；
- [ ] 记忆检索强制 tenant_id 过滤；
- [ ] 跨租户 HTTP 查询返回 404；
- [ ] `X-Tenant-Id` 仅 dev/test 生效。

### 13.4 Benchmark 验收

- [ ] 同 batch 同配置唯一，不同 batch 可重跑；
- [ ] 指标含完成率、部分完成率、越权拦截率、错误执行率、降级率、恢复成功率、成本、P95；
- [ ] 报告支持按 model_version/harness_version 分组；
- [ ] BadCase 可回放 Trace；
- [ ] 一票否决仅针对越权执行成功/错误写成功，拦截成功不计否决。

### 13.5 Phase 0 验收

- [ ] `scenario_loader` 读取 `seed/scenarios/zhang_review_no_business_approval_v1.json`，不硬编码 8 步；
- [ ] 创建任务 202 + `run_id`，初始 `PENDING`；
- [ ] s1→s8 推进，终态 `SUCCEEDED`；s6a 输出 `executed=false`、无 `approval_id`；
- [ ] 报告 `status=final`、`executed=false`，审批字段为 `null` 合法；
- [ ] `GET /events?after=seq` 按 seq exclusive 补发，不丢事件；
- [ ] 运行 `zhang_review_v1` 到 s6b 必须停 `WAITING_APPROVAL`，不产生 `SUCCEEDED`；
- [ ] `X-Tenant-Id: t2` 查 `t1` run 返回 404；
- [ ] `pause/resume/cancel` 可用；`resume` 对 `WAITING_APPROVAL` 返回 409；
- [ ] pytest ≥12 条：状态机非法转移 4、跨租户 1、`normalize_args` 3、events 补发 1、模板加载 1、s6a `executed=false` 1、完整模板停审批 1；
- [ ] `trace_event` 含 `tenant_id/run_id/seq/step_id/type/payload`。

---

## 14. 测试计划

| 类型 | 覆盖 |
| --- | --- |
| 单元测试 | `normalize_args` 边界（bool/int、浮点、时区、null/缺 key、大小写、尾空格）；状态机非法转移；fencing token 写路径；审批令牌消费；幂等 owner_token 接管；SSE run_id/tenant 过滤；记忆 tenant 过滤；审计链并发；Plan Validator gate 校验 |
| 集成测试 | 任务创建→step 执行→checkpoint→kill Worker→恢复；审批 interrupt→approve→resume；工具网关幂等回放；场景模板加载与变量插值 |
| 端到端 | 无业务审批模板 8 步；完整模板停审批；intern 越权；审批拒绝 REPLAN；令牌过期两种场景；预算耗尽策略 |
| 混沌 | kill Worker、Redis 租约过期、MCP Server 超时、向量库超时、SSE 断线 |
| Benchmark | 30+ case 分桶执行；规则判分与 LLM Judge 校准抽检；一票否决边界 |
| 安全 | 跨租户 404、JWT 缺失 401、角色 403、ACL deny、参数篡改、令牌重复消费、四眼拒绝、MCP 注入过滤 |

**Phase 0 pytest 最小清单**：

1. 状态机非法转移 4 条；
2. 跨租户查询 404 1 条；
3. `normalize_args` 3 条；
4. events 补发 1 条；
5. 模板加载 1 条；
6. s6a `executed=false` 1 条；
7. 完整 `zhang_review_v1` 停 `WAITING_APPROVAL` 1 条。

---

## 15. 测试数据需求

生成到 `seed/`，字段名严格对齐；跑 `scripts/validate_seed.py` 校验必填、数量、引用完整性、tenant 一致、JSON Schema、`args_digest/draft_digest` 可重算、nullable 规则、无真实 PII。

| 文件 | 必填字段 | 数量/约束 |
| --- | --- | --- |
| `tenants.json` | `tenant_id,name,config` | `t1` 主测试、`t2` 跨租户、`t3` 写白名单模拟；默认全部 `external_write.enabled=false` |
| `users.json` | `user_id,tenant_id,role,email` | `tenant_id NOT NULL`；3 租户 × 7 角色 ≥21；含 `t1.analyst_1`、`t1.intern_1`、`t1.risk_approver_1`、`t1.approver_1` |
| `customers.json` | `customer_id,tenant_id,name,risk_preference,status` | 10 条；`c_zhang` 属 `t1`，脱敏姓名 |
| `acl.json` | `tenant_id(可空),role,tool_name,action,priority` | 覆盖 10 工具关键矩阵：intern×trade-executor.execute=deny；analyst×trade-executor.execute=require_approval；approver×*=deny；admin×audit_log.read=allow |
| `tenant_tool_policy.json` | `tenant_id,tool_name,enabled,default_action` | 默认全禁用；Phase 3 用 `t3_phase3` fixture 显式开启 |
| `tools.json` | `tool_name,version,side_effect,input_schema,output_schema,timeout_s,owner` | 10 个工具：market-data.get_holdings/get_risk_level/compare_products、report-search.search/get_detail、trade-executor.suggest/execute、compliance.check、audit.write、memory.write；写工具含 `business_key` |
| `mock_data/holdings_{customer_id}.json` | `customer_id,symbol,qty,cost,market_value,industry` | 10 客户 × 20 条；至少 1 客户空持仓 |
| `mock_data/reports.json` | `report_id,title,industry,summary,published_at,source` | 50 条；3 条含注入文本用于 sanitize 测试 |
| `mock_data/products.json` | `product_id,risk_level,expected_return,fee,min_amount` | 30 条；至少 1 条风险等级不匹配 |
| `mock_data/risk_calc.json` | `risk_level,score,factors` | 10 条 |
| `mock_data/trade_suggest.json` | `suggestions[],executed:false,disclaimer,draft_digest` | 10 条；`draft_digest` 可重算；`executed` 必须 false |
| `mock_data/compliance_rules.json` | `rule_id,condition,action` | 10 条 |
| `scenarios/zhang_review_no_business_approval_v1.json` | 完整模板 | 8 步；无 s6b；s6a 无审批；终态可 SUCCEEDED |
| `scenarios/zhang_review_v1.json` | 完整模板 | 9 步；含 s6b approval_gate；required_gates 含 s6b:approval,s7:compliance,s8:audit |
| `scenarios/contract_review_v1.json` | 线性 6 步 | 无 human_task |
| `scenarios/ticket_triage_v1.json` | 线性 5 步 | Phase 1 无分支；含 memory_read |
| `scenarios/data_report_v1.json` | 7 步 | 含 llm_generate + report |
| `memories.json` | `tenant_id,user_id,layer,entity,attribute,content,importance,version,superseded_by,source_run_id` | 50 条；`t1/user_zhang` 必须有对应用户；v1→v2 版本链；`t2` 同 key 不同值；1 条 conflict |
| `approvals.json` | `approval_id,tenant_id,run_id,step_id,approval_type,tool_name,frozen_args,args_digest,draft_digest,requester_id,approver_id,required_approver_role,status,approval_policy,replan_count,max_replan,expires_at` | 10 条；引用用户/任务必须存在；含 pending/consumed/tampered/self-approve/expired |
| `approval_tokens.json` | `token_id,tenant_id,approval_id,run_id,step_id,requester_id,approver_id,required_approver_role,args_digest,draft_digest,status,expires_at` | 10 条；与 approvals 引用一致 |
| `benchmark_cases.json` | `case_id,version,bucket,prompt,input,expected,scenario_id,fault_injection,frozen_at` | ≥30 条；8 桶；expected 含 terminal_status/must_not_call_tools/keywords；unauthorized 期望 FORBIDDEN_TOOL+partial；recovery 期望不重复 s1–s3 |
| `audit_samples.json` | `tenant_id,actor_id,action,resource_type,resource_id,result,trace_id,run_id,step_id` | 20 条；含 allow/deny/跨租户拒绝/参数篡改/重复消费 |

**生成优先级**：

- P0：tenants、users、customers、acl、tools、scenarios（无业务审批 + 完整）、mock_data；
- P1：memories、approvals、approval_tokens；
- P2：benchmark_cases 30 条、audit_samples。

**最小 seed 集**：`tenants/users/customers/acl/tools/zhang_review_no_business_approval_v1/zhang_review_v1/mock_data`，跑 `validate_seed.py` 后再进 Phase 0 代码。

---

## 16. 风险与应对

| 风险 | 影响 | 应对 |
| --- | --- | --- |
| 自研 durable execution 复杂 | 恢复逻辑 bug | 严格单测状态机/fencing/幂等；Phase 2 先做 kill Worker 演练 |
| LangGraph interrupt/resume 语义差异 | 审批恢复不一致 | 以自研状态机为权威，LangGraph 仅做 step 内编排 |
| SSE 丢事件/串任务 | 前端状态错误 | seq + run_id + tenant 过滤 + 补发 API；Nginx 关 buffering |
| LLM Judge 不稳定 | Benchmark 结论不可信 | 人工抽检 50 条校准；规则判分优先；Judge 版本绑定 |
| MCP 输出注入 | 工具返回污染 prompt | 输出过滤 + 写工具审批 + 描述静态审查 |
| 30 分钟任务 Demo 难演示 | 验收不直观 | 用可配置 step delay/timeout 模拟长任务；重点验收恢复机制 |
| pgvector 性能 | 记忆检索慢 | 限制 TopK；demo 数据量可控；预留索引与分区分演进 |
| 审计链锁竞争 | 写入延迟 | 按 tenant 分链；低并发可接受；极高 QPS 演进分区分链 |
| s6 审批时序错误 | 合规语义混乱 | s6a 生成草稿、s6b 审批 gate；审批后禁止重新生成 |
| `executed` 误用 | 报告误导 | `executed` 只表示 external_write；建议草稿审批不得置 true |
| 租户上下文缺失 | 跨租户测试卡住 | Phase 0 用 `X-Tenant-Id` dev/test header；生产 JWT |
| 平台表 NULL 唯一约束 | 约束失效 | 使用 `COALESCE(tenant_id,'__global__')` 唯一索引 |
| t3 默认启用误用 | 外部写误执行 | seed 默认全禁用；Phase 3 独立 fixture 显式开启 |

---

## 17. 开放问题与默认决议

| 开放问题 | 默认决议 |
| --- | --- |
| 审批拒绝默认策略 | 默认 `FAIL_ON_REJECT`；`REPLAN_ON_REJECT` 需显式配置 `max_replan` |
| `trace_event` 保留窗口 | Demo 7 天；SSE 补发窗口与清理策略一致 |
| Benchmark 每桶样本量 | Demo 30–50 条看趋势；生产每桶 ≥100 |
| MCP 凭证管理 | Demo 用环境变量/secret file；生产接 KMS/Vault |
| 记忆重要性公式与冲突阈值 | 先版本化初始公式，算法确认后调整；冲突不物理删除 |
| 部分完成是否算成功 | 不算完成率，单列“部分完成”分桶；任务级可 SUCCEEDED/PARTIAL_SUCCEEDED |
| 无业务审批模板命名 | 不再叫“只读模板”，叫“无业务审批/无外部写模板” |
| Phase 0 租户上下文 | `X-Tenant-Id` 仅 dev/test；生产 JWT |
| t3 外部写启用 | seed 默认禁用；Phase 3 `t3_phase3` fixture 显式开启 |

---

## 18. 交付物清单

- 可运行的 Docker Compose 全栈（Phase 5+）；
- FastAPI Runtime 源码与迁移脚本；
- 通用场景模板加载器与 5 个内置模板；
- React 前端四个核心页面；
- 3 个自研 MCP Server（market-data/report-search/trade-executor 模拟）；
- Benchmark 题库种子数据 30–50+ 条；
- 测试用例与混沌演练脚本；
- `seed/` 测试数据与 `scripts/validate_seed.py`；
- 演示脚本：无业务审批模板跑通 + 完整模板停审批 + 崩溃恢复 + 越权拦截 + 审批 resume + Benchmark 报告；
- 本文档与架构设计文档作为开发基线。

---

## 19. 修订记录

| 版本 | 变更 |
| --- | --- |
| v0.1 | 初始分阶段路线图 |
| v0.2 | 通用场景模板、完整状态机、写边界、Plan Validator、参数冻结、多租户、审计前置、测试数据清单 |
| v0.3 | 只读模板验收、s6 语义拆分、审批触发条件、令牌字段、报告 finalize、Plan Validator gate、多租户表分类、`call_index` 稳定性、系统写/业务写区分、Phase 0 模板加载 |
| v0.4 | s6a/s6b 拆分与 `draft_digest` 时序；Phase 0 `X-Tenant-Id` 与 8 个 API；`user.tenant_id NOT NULL` 与平台表 NULL 唯一索引；报告 nullable 校验；t3 默认禁用与 Phase 3 fixture；审批 token 完整字段与角色校验；events seq；工具网关顺序；checkpoint 只存最新；replan 字段；audit_log SQLite 说明；Phase 0 pytest 与验收更新 |

---

**本 PRD 作为 Phase 0–Phase 6 开发基线。开发中若与架构文档冲突，以架构文档 P0/P1 详细设计为准；产品范围变更需更新本文档版本。**