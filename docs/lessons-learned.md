# 踩坑归档（Lessons Learned）

> 每完成一个阶段，把开发中踩过的坑、根因与修复方式记录在这里，避免重复踩坑。

## Phase 0（2026-12-18）

### 1. required_gates 前缀匹配写错
- **现象**：`zhang_review_v1` 校验永远报 "approval gate s6b missing from required_gates"。
- **根因**：`{g + ":" for g in gates}` 生成的是 `"s6b:approval:"`，而不是 `"s6b:"`；`in` 判断永远 False。
- **修复**：比较 `gate.split(":")[0]`，用集合 `gate_step_ids` 判断 step 是否被 gate 引用。
- **教训**：集合推导里做字符串拼接再 `in` 判断，不如先把两边都归一化到同一粒度再比较。

### 2. FastAPI 请求体被当成 query 参数（422 Field required）
- **现象**：`POST /tasks` 返回 422，`loc: ["query", "body"]`。
- **根因**：`tasks.py` 使用了 `TaskCreate` 但**没有 import**；配合 `from __future__ import annotations`，
  FastAPI 无法解析注解，把它降级为 query 参数。
- **修复**：补上 `from runtime.api.schemas import TaskCreate`。
- **教训**：`from __future__ import annotations` + 拼写/漏 import 的注解，错误会延迟到运行时以非常隐晦的方式爆发。FastAPI 路由签名要靠 IDE 未定义名检查兜底。

### 3. 工具网关分发表漏注册系统写工具
- **现象**：s8（memory_write 步骤）报 `TOOL_FAILED`。
- **根因**：`audit.write` / `memory.write` 的实现走特殊分派（需要 ctx），但代码先查通用表 `_IMPLS`，查不到就直接抛错，特殊分支永远走不到。
- **修复**：分派前先判断系统写工具，再用两张表（`_IMPLS` / `_SYSTEM_IMPLS`）。
- **教训**：**先分派、后查表**；通用查找的 "not found 即报错" 要放在类型特判之后。

### 4. 系统内部写步骤的 ACL 角色用错
- **现象**：intern 跑 deny_probe 场景，s2（写工具）正确 FORBIDDEN_TOOL，但 s3（audit.write 系统写）也被拒。
- **根因**：executor 用发起用户的角色（intern）评估所有步骤的 ACL；但按 PRD，`system_internal` 写是系统 Worker 的行为（PRD 2: system 角色"执行 step、调用工具网关"），不应以用户角色评估。
- **修复**：`memory_write` 类型步骤固定用 system 角色过 ACL，审计记录仍挂原发起人。
- **教训**：**"谁执行"和"谁发起"是两个身份**。工具网关的角色评估要区分执行身份（system Worker）与业务身份（发起用户）。

### 5. 终态 CAS 与 error_code 两次提交的可观测竞态
- **现象**：测试轮询到任务 `FAILED` 后读 `error_code` 偶尔为 None。
- **根因**：executor 先 CAS `RUNNING→FAILED` 提交，再单独 commit 写 `error_code`；观测方在两次提交之间读到 FAILED 但没有 error_code。
- **修复**：先写 `error_code`（任务仍 RUNNING），再 CAS 终态——保证"看到 FAILED 时 error_code 必然已提交"。
- **教训**：**先写字段、后转终态**。凡是被外部轮询的状态机，终态转移前必须保证终态伴随的元数据已落库。

### 6. AI 辅助写代码时的文件损坏（开发流程坑）
- **现象**：多个文件的 Write/Bash 写入出现语法错乱（残缺 import、乱码表达式），且当时不易察觉。
- **修复/预防**：所有生成代码**每段写入后立即 `ast.parse` 校验语法**；修复坏行用脚本化精确替换而非重写整文件；seed 数据与场景模板用独立校验脚本（`validate_seed.py`）兜底。
- **教训**：对生成代码建立"写完即校验"的闭环，语法错误不过夜。

### 7. pytest 临时库与 startup 事件
- **现象**：ad-hoc 脚本直接 `TestClient(app)` 报 `no such table: user`。
- **根因**：不进 context manager 的 `TestClient` 不会触发 FastAPI startup 事件，`run_bootstrap` 没跑。
- **教训**：初始化逻辑不要只挂在 startup 钩子上；测试/脚本路径提供显式 `run_bootstrap()` 入口（现在 pytest conftest 显式调用）。

## Phase 1a（2026-12-18）

### 8. validate 步骤与报告 finalize 耦合
- **现象**：`contract_review_v1`（无 report 落库步骤）在合规校验步骤 TOOL_FAILED。
- **根因**：`_finalize_report` 假定 validate 步骤前必有 report 草稿（zhang 模板特有 s5 report_draft），查不到就抛错——把"合规校验"和"报告 finalize"两个概念耦合在了一起。
- **修复**：无 report 草稿时 validate 只返回校验结果；有草稿才 finalize。
- **教训**：通用模板里，步骤的"副作用"（finalize 落库）必须由模板显式声明（如独立步骤类型），不能隐式绑定在步骤类型上。

### 9. SQLite 默认 journal 模式下多线程读写互卡
- **现象**：测试数量增加后，全量跑偶发任务状态轮询超时；单文件跑又全过。
- **根因**：SQLite 默认 rollback journal 模式下写锁排他读；executor 后台线程频繁 commit 会阻塞 API 线程读，负载上升后 5s busy timeout 不够。
- **修复**：连接时设 `PRAGMA journal_mode=WAL` + `busy_timeout=10000`；全量测试 24.6s → 5.9s，且 3 次连跑稳定。
- **教训**：**任何 SQLite + 多线程（后台 worker + HTTP）的组合，WAL 应是默认配置**，不是可选项。Phase 2 切 Postgres 后此问题消失，但 Demo 阶段所有本地验证都受益。

### 10. mock LLM 分发不能依赖 step_id 约定
- **现象**：新模板的 llm_generate 步骤走到 zhang 模板专用的 report 草稿生成器，输出 schema 校验失败。
- **根因**：`_mock_llm_generate` 用 `step_id == "s6a"` 判断走哪个 mock 生成器——step_id 是模板作者的自由，不是框架契约。
- **修复**：模板 llm_generate 步骤显式声明 `generator` 字段，框架按注册名分发；框架不认业务语义。
- **教训**：**框架只能依赖模板里显式声明的契约字段，永远不要依赖模板作者对 step_id 的命名习惯**（PRD 5.1"框架不认业务"的延伸）。

## Phase 1b（2026-12-18）

### 11. 模型别名 ≠ API 模型名
- **现象**：`GLM-5.3-Flash[1M]` 请求网关报"不在支持列表中"。
- **根因**：`[1M]` 是 Claude Code 客户端配置里的显示别名，不是 API 模型名。
- **修复**：GET `/v1/models` 列出网关实际支持的名字，用 `GLM-5.3-Flash`。
- **教训**：**接入任何网关先查 `/v1/models` 拿权威列表**，不要照抄客户端配置里的别名。

### 12. thinking 模型会吃光 max_tokens，text 为空
- **现象**：s6a 长参数 prompt 下 LLM 返回空文本，解析降级 L3 失败。
- **根因**：GLM-5.3-Flash 默认开启 thinking，且 thinking tokens 计入 `max_tokens`；长 prompt（20 条持仓）思考耗尽 2048 token，`stop_reason=max_tokens`、text 为空。
- **修复**：三管齐下——`LLM_MAX_TOKENS` 提到 8192；请求带 `thinking: {"type": "disabled"}`（步骤生成是确定性 JSON 任务，不需要深度思考）；client 对空 text 抛 `LLMError` 走 mock 降级（FR-13）。
- **教训**：**接入 thinking 模型必须处理"思考吃预算"**：检查 `stop_reason` 与 text 是否为空；确定性结构化输出默认关 thinking。

### 13. SQLite 的 DateTime(timezone=True) 不保留时区
- **现象**：`_check_budget` 计算 wall time 报 `can't subtract offset-naive and offset-aware datetimes`。
- **根因**：SQLite 把 timestamp 存为字符串，读回是 naive datetime；与 aware 的 `utcnow()` 相减即炸（Postgres timestamptz 无此问题）。
- **修复**：比较前 `if started.tzinfo is None: started = started.replace(tzinfo=timezone.utc)`。
- **教训**：**SQLite 上所有 datetime 比较前必须做 aware/naive 归一化**；封装一个工具函数比散落 replace 更稳（后续统一）。

### 14. 测试必须与真实 LLM 隔离
- **现象**：.env 加载后 89 条测试全部走真实 LLM，套件从 6s 涨到 2.5 分钟且依赖网络。
- **修复**：conftest 强制 `LLM_PROVIDER=mock`（import runtime 前）；真实 LLM 测试独立成 `test_llm_real.py`，内部 fixture 显式切 real + 240s 超时（网络波动容忍）。
- **教训**：**网络依赖测试必须显式 opt-in**，默认套件离线、快速、可重复；真实集成测试单独文件并给足超时。

### 15. create_all 不会迁移已存在的表
- **现象**：Task 模型加 `tokens_in` 列后，本地旧 dev 库报 `no such column`。
- **根因**：`Base.metadata.create_all` 只建缺失的表，不做 ALTER。
- **修复**：删 dev 库重建（测试库每次重建无此问题）；Alembic 迁移在 Phase 2 接入。
- **教训**：**加列必须配套迁移路径**；demo 阶段至少在 README 提示"模型变更后删除本地 *.db 重建"。

## Phase 2（2026-12-18）

### 16. 新模型模块必须注册进 create_all
- **现象**：`lease/checkpoint/idempotency_record` 三张表始终不存在，executor 报 `relation "lease" does not exist`。
- **根因**：`Base.metadata.create_all` 只建"已 import 的模型类"；`reliability.py` 没人 import，模型从未注册进 metadata。
- **修复**：`init_db()` 里显式 `from runtime.orchestrator import reliability`。
- **教训**：**模型文件不是"定义了就会被建表"——必须被 import 过才进 metadata**；每个新模型模块都要在 init_db 挂钩（或统一 models/__init__ 聚合导出）。

### 17. fencing token 代次必须持久递增，释放租约不能删行
- **现象**：`release_lease_any` 删行后，下一次 acquire 的 token 从 1 重新开始，新旧 Worker token 相同，fencing 检查失效。
- **修复**：租约行不删除——释放 = `owner_id="released"` + 过期时间置过去，代次计数持续累加。
- **教训**：**单调递增的代次计数器不能依附于会被删除的行**。 fencing 的正确性依赖"新代次 > 一切旧代次"，删除计数载体就破坏了不变量。

### 18. Python 模块级变量在函数内赋值必须 global
- **现象**：`MOCK_CRASH_AT_STEP = None`（崩溃后复位钩子）触发 `UnboundLocalError`。
- **根因**：函数内对模块变量赋值会把它变成局部变量，除非声明 `global`。
- **教训**：测试钩子这类"读-判-写回 None"的模式，要么 global，要么放进一个 dict 容器（`_hooks["crash_at"]`）避免赋值语义。

### 19. pause/cancel 必须释放租约
- **现象**：pause→resume 后任务永远 RUNNING 不推进：resume 的新 Worker 拿不到租约（旧 Worker 的 30s TTL 还没过），spawn 直接 return。
- **修复**：pause/cancel 端点同步释放租约（保留代次）。
- **教训**：**管理操作与租约生命周期要联动**；任何让 worker 停止的状态转换，都要考虑它持有的锁/租约/占位由谁清理。

### 20. Docker Hub 在国内直连超时
- **现象**：`docker compose up` 拉 redis:7-alpine 超时。
- **修复**：compose 直接用 DaoCloud 镜像源（`docker.m.daocloud.io/library/redis:7-alpine`）；本机已有 postgres:16-alpine 无需重拉。
- **教训**：compose 文件里写死可用镜像源比每次手动 pull 稳定；端口规划避开本机已有服务（本项目 15433/16379）。

## Phase 3（2026-12-18）

### 21. helper 函数误改引用端点依赖
- **现象**：批量替换 `tenant_id -> identity.tenant_id` 后，`_get_task_or_404`（普通 helper）里引用了不存在的 `identity`，NameError。
- **根因**：脚本化文本替换不区分 FastAPI 端点（有 Depends 注入）与普通函数（只有参数）。
- **教训**：**跨函数批量重命名必须区分调用上下文**；helper 保持纯参数签名，端点层负责传 `identity.tenant_id`。

### 22. hash entry 的时间戳必须用落库值
- **现象**：审计链 verify 全部断链。
- **根因**：append 时用 `utcnow()` 计算哈希，但落库的 `created_at` 由服务器默认值生成（server default / ORM default 二次取时），两者相差微秒，verify 复算永远不等。
- **修复**：先 flush 拿到 row 的最终 `created_at`，用它计算 hash 再写回。
- **教训**：**哈希链的内容必须来自"最终存储状态"而非"构造时的临时值"**；任何签名字段都要在持久化后复算验证。

### 23. WAITING_APPROVAL 的 resume 也要释放租约
- **现象**：审批通过 resume 后任务卡 RUNNING：新 Worker spawn 拿不到租约（旧 Worker 进 WAITING_APPROVAL 时租约还挂着）。
- **修复**：审批 resume 端点消费令牌后 `release_lease_any`（同 pause/cancel）。
- **教训**：**"Worker 停止推进"的每一条出口（pause/cancel/WAITING_APPROVAL/crash）都必须处理租约**；列出状态机的全部暂停点并逐点检查资源清理，不要只记最明显的两条。

### 24. NotNullViolation：单元测试造数据不能绕过模型不变量
- **现象**：`consume_token_atomic` 单测里 approval 没填 approver_id，create_token 插 approval_token 违反 NOT NULL。
- **根因**：PRD 要求 approval_token 除 consumed_at 外 NOT NULL；测试 fixture 忘了 approval 已"批准"（有 approver）这个前提。
- **教训**：单测造数据也要满足表级约束的真实前提；fixture 就是合约的一部分。

## Phase 4（2026-12-18）

### 25. 切片替换吃掉"位置在后"的无关函数
- **现象**：替换 `_impl_memory_write` 后 `call_tool/get_tool/_dispatch_impl` 全部消失，`AttributeError: no attribute 'call_tool'`。
- **根因**：用 `src.index(旧函数头)` 到 `src.index("\n\n\n_IMPLS")` 做区间替换，但这区间里除了目标函数还有 4 个无关函数（定义顺序：memory_write → get_tool → call_tool → … → _IMPLS）。
- **修复**：按行定位函数起止（下一个 `def get_tool` 前），逐行重建。
- **教训**：**区间替换必须先确认区间内没有其他定义**——最稳的锚点是"下一个顶层 def/class"，而不是下一个数据结构；Python 里函数定义顺序和逻辑分组常不一致。

### 26. 同 key 记忆写入必须一律 supersede
- **现象**：内容相似（diff 相似度 0.92）的第二次写入没走版本链，检索出 2 条有效记录。
- **根因**：把"supersede"和"conflict"两个概念绑在了一起——只有冲突才 supersede。
- **修复**：同 entity+attribute 写入一律 supersede 旧版（版本链是主键语义）；相似度只决定是否额外标记 conflict（人工确认队列）。
- **教训**：**版本链（key 语义）与冲突检测（内容语义）是正交的两件事**；PRD FR-28"实体+属性主键 + superseded_by"说的就是前者。

## Phase 5 前端联调夜（2026-12-18）

### 27. LLM 会编造 digest 字段导致数据库截断
- **现象**：真实 LLM 模式任务静默卡死，trace 停在 step_completed；日志尾部才见 `StringDataRightTruncation: varchar(64)`。
- **根因**：LLM 与 mock 输出 merge 时，模型把 `args_digest` 字段填成了自己的文本（"customer_id=...;risk_level=..."，>64 字符），覆盖了合法 sha256 摘要，Postgres 严格长度校验拒绝 UPDATE，executor 线程死亡且任务卡 RUNNING。
- **修复**：merge 后校验 digest 字段——非 64 位十六进制的一律回退 mock_base 值；同时 digest 列宽放到 128（防御）。
- **教训**：**LLM 输出的"系统字段"（digest/版本/布尔标志）永远不可信，merge 白名单化**：结构内容可覆盖，契约字段必须程序侧生成。另外静默线程死亡要靠"事件停滞检测"兜底（已在 SSE stream_end 里部分实现）。

### 28. .env 只在 pytest 加载，uvicorn 进程拿不到
- **现象**：dev 启动后 executor 用 SQLite（`no such column`），配置解析测试又显示 Postgres 正确。
- **根因**：`.env` 加载写在 conftest（测试路径）；uvicorn 启动路径没有任何 .env 加载逻辑。
- **修复**：config.py import 时统一加载 .env（setdefault 语义，真实环境变量优先）。
- **教训**：**配置加载必须放在唯一的入口（config 模块），而不是各消费方各自实现**；"测试能跑"≠"进程能跑"。

### 29. Windows 下 netstat/awk 杀进程不可靠
- **现象**：多次"重启后端"后旧行为仍在——旧 uvicorn（系统 Python 启动的）一直占着 8000，taskkill 传错了 PID。
- **修复**：用 `Get-CimInstance Win32_Process WHERE CommandLine LIKE '%uvicorn%'` 精确杀；wrapper 父进程+真实子进程都要杀。
- **教训**：Windows 上端口→PID→进程的映射经 wrapper（venv launcher）后会分裂成两个进程；按命令行匹配比按端口匹配可靠。

### 30. LLM 长调用超过租约 TTL → Worker 静默自裁（Phase 5 夜）
- **现象**：后台线程模式任务稳定卡在 RUNNING（同步复现又正常），无 crash 日志、无 crash 事件，py-spy 线程消失。
- **根因**：GLM 调用最长 60s（read timeout）> 租约 TTL 30s；LLM 返回后 `verify_lease` 失败，executor 按"租约丢失"**正常 return**——不是异常，所以没有任何日志。同步复现快、后台复现慢，纯属网络抖动差异。
- **修复**：补上 PRD FR-06 一直欠着的心跳——`run_task` 期间 10s 间隔 `acquire_lease` 自续期（token 递增，token_box 共享给 checkpoint 写入）；LEASE_LOST 退出时写 trace 事件可观测。
- **教训**：**任何"静默 return"的守卫分支都要留痕**；租约 TTL 的前提是"操作粒度 < TTL"，长阻塞调用（LLM/外部 IO）必须配心跳，否则 TTL 就成了自杀定时器。这也是"同步测试全过、真实运行卡死"类问题的经典来源：**守卫条件依赖时间，测试里时间不可控**。

### 31. 崩溃 Worker 留下僵尸心跳 → 租约被永久续期，接管者永远拿不到
- **现象**：Benchmark recovery 桶崩溃接管后任务永久卡 RUNNING；接管 spawn 已发出，`acquire_lease` 却失败。
- **根因**：`run_task` 的心跳线程只在正常路径（终态/审批/预算/失败）set `heartbeat_stop`；模拟崩溃走异常路径，心跳线程 daemon 存活且 owner 匹配续租成功——**死掉的白领还在给死人续房卡**。
- **修复**：`run_task` 的 `finally` 里无条件 `heartbeat_stop.set()`。
- **教训**：**后台辅助线程的生命周期必须绑定主循环的 finally，而不是每个成功路径**；新增"提前退出"分支（异常、崩溃、自裁）时要逐个检查它是否经过 finally。

### 32. detached ORM 对象二次 merge → 已落库字段被内存旧值覆盖
- **现象**：Benchmark run 的判分结果落了库，但 metrics（耗时/token）永远是 `{}`。
- **根因**：`_wait_terminal` 用 `merge(bench)` 正确写入了 metrics；随后 `_grade` 对同一个 detached 的 `bench` 对象再 `merge`——内存里 metrics 还是 None，merge 把 None 覆盖回数据库。
- **修复**：后续更新改成 `session.get(BenchmarkRun, bench.id)` 取持久行再改字段。
- **教训**：**detached 实例是旧快照，merge 会把旧快照整行写回**；跨 session 的多次更新要么全程重取，要么只改目标字段（get→set），不要混用 merge。

### 33. spawn() 对活跃线程是 no-op：崩溃后立即派接管线程会被吞掉
- **现象**：runner 在 `_execute_case` 后立刻 `_expire_lease + spawn`，新 Worker 没起，任务卡 RUNNING。
- **根因**：executor.spawn 用 `_active_threads` 防重入，原 Worker 线程还没退出（甚至还没崩到 s2），spawn 直接 return；等原线程真崩了，没人再 spawn。
- **修复**：派接管者前轮询 `_active_threads` 等崩溃线程退出（15s 上限），再 expire lease + spawn。
- **教训**：**幂等/防重入守卫会把"过早的调用"静默吞掉**；编排"旧线程退出 → 新线程接管"这种时序依赖，必须显式等待前置条件，不能假设调用顺序即执行顺序。

### 34. Benchmark case 复用共享状态 → 跨批次污染版本链与相似度判定
- **现象**：memory_conflict 桶单跑 PASS，跟在 recovery 桶后面跑就 FAIL（conflict=False）。
- **根因**：case 用固定 entity/attribute（c_zhang/last_review），前序 case 的场景写入留下版本链；本 case 的任务写入内容与历史内容相似度 ≥0.55，不再标记冲突。
- **修复**：case 执行前清掉该键的历史记忆，保证前置干净（v1=first，场景写入 v2 触发冲突）。
- **教训**：**评测用例要么独占键空间，要么执行前重置前置状态**；"复用共享 demo 数据 + 相似度判定"的组合，评测结果取决于运行顺序，这种 flaky 必须在 runner 层消灭。

### 35. 审批 gate 硬编码 s6a：对话生成的场景全部开不了审批
- **现象**：chat 规划生成的交易流程跑到 approval_gate 就 `TOOL_FAILED: s6a draft output missing`。
- **根因**：`_approval_gate` 写死从 step_id=="s6a" 取草稿——那是 seed 场景的约定，不是框架契约。任何非模板来源（对话规划、composite）都会踩中。
- **修复**：草稿来源泛化——优先 s6a，否则从 gate 的上游步骤找含 `suggestions`/`draft_digest` 的输出（找不到再扩大到全部成功步骤），都没有才 fail-closed。
- **教训**：**框架内部不要引用具体模板的 step_id**；"从依赖里找输入"要处理"上游存在但没有所需字段"的情况（候选非空 ≠ 候选可用）。

### 36. 变量插值：路径约定是 steps.<id>.output.<字段>，且 null 视为未解析
- **现象**：对话生成的计划引用 `{{steps.s1.total_market_value}}`（少了 .output）或引用了值为 null 的字段（top_industry），统统 `unresolved variable` fail-closed。
- **根因**：路径契约是 `steps.<id>.output.<field>`；mock 数据里 null 字段也会被判定为未解析。LLM 不读代码，自然按直觉写路径。
- **修复**：规划器 prompt 里写死路径约定与 null 陷阱；mock 计划只用必有字段。
- **教训**：**给 LLM 的契约必须像 API 文档一样写明路径格式与边界值行为**；"运行时约定"不写进 prompt，LLM 第一次就会踩。

### 37. 哈希词袋嵌入对中文失效：无空格分词导致整句成一个 token
- **现象**：语义检索测试里"客户风险偏好"查不到"客户偏好保守型理财产品"，相似度接近 0。
- **根因**：`re \w+` 对中文整句匹配成一个巨型 token——查询与内容没有共同 token，余弦恒为 0。
- **修复**：CJK 按二元组（bigram）切分 + 原词保留，西文按词；查询/内容两侧一致。
- **教训**：**任何面向中英文混合文本的 token 化，必须显式处理 CJK 无空格特性**；测试要用真实中文 query 验证排序，不能只测"不报错"。

### 38. finally 引用主流程才赋值的变量：早期 return 全部变成 UnboundLocalError
- **现象**（对抗性审查发现）：spawn 在别的 Worker 持有租约时调用，`run_task` 在租约分支 return，
  finally 里 `heartbeat_stop.set()` 抛 UnboundLocalError，且每条这种退出都写一条假 `executor_crash` 事件污染任务事件流。
- **修复**：heartbeat_stop/token_box 移到 try 之前初始化。
- **教训**：**finally 的引用面必须在 try 前就绪**；给主流程加 finally 清理时，要审查所有提前 return 的路径。

### 39. import 时快照 vs 运行时热更新：`from config import X` 拿不到新值
- **现象**（审查发现）：benchmark runner 用 `from runtime.config import LLM_PROVIDER` 快照判断"是否需要切换 provider"，
  Settings 界面热更新后快照过期——mock 批次悄悄打真实 LLM（烧钱），或结束后把管理员保存的配置悄悄改回去。
- **修复**：调用时读 `config.LLM_PROVIDER`，用 `swapped` 局部变量记录是否切换。
- **教训**：**支持热更新的配置一律 `config.X` 属性访问（运行时查），禁止 from-import 快照**；恢复"原值"也要用同一个调用时快照。

### 40. 测试性故障注入会毒化后续用例与生产任务
- **现象**（审查发现）：`gateway.inject_failure` 的未消费计数与 `MOCK_CRASH_AT_STEP` 跨 case 泄漏
  ——mock 全量批次里 bc_017 剩余失败次数让后面的 recovery case 假失败；crash 钩子让下一个碰到该 step 的任务假崩溃。
- **修复**：每个 case 的 finally 里 `_clear_faults`；run_batch 结束无条件清理。
- **教训**：**任何"注入全局状态"的测试装置，清理必须绑定在最小作用域的 finally 上**，而不是整个批次的收尾。

### 41. 无序召回池 + Python 侧排序 = 默默丢掉最重要的记忆
- **现象**（审查发现）：语义检索把 SQL `order_by().limit()` 换成无序池 `limit(50)` 再 Python 排序，
  行数超过池大小后，池内容取决于 DB 返回顺序（rowid）——新记忆永远进不了候选。
- **修复**：池内先 `order_by(importance.desc, id.desc)` 再截断，Python 侧只做语义重排。
- **教训**：**应用层重排不能替代 SQL 侧的截断排序**；`LIMIT` 没有配 `ORDER BY` 时结果是"任意 N 条"，不是"前 N 条"。

### 42. 对话生成的动态计划：所有安全前提都必须代码侧强制，prompt 只是建议
- **现象**（审查发现一批）：LLM 生成的计划可能 (a) 用 `validate` 类型携带 external_write 工具绕过 gate 注入；
  (b) 步骤引用 `{{input.x}}` 但 plan.input 缺失 → 编造的 c_zhang 被静默执行；幻觉 scenario_id → 500 而非可读回复。
- **修复**：external_write 仅允许 tool_call（其他类型直接拒绝）；gate 接管写步骤全部数据依赖；
  引用输入缺失 → plan_rejected 可读回复；ScenarioLookupError 进 except 与 PlanInvalidError 同路。
- **教训**：**LLM 输出作为"计划"时，安全不变量（审批/租户/输入完备性）要在清洗循环里逐条代码断言**，prompt 提示只能降低概率，不能保证。

### 43. 对话生成的计划链路：LLM 输出质量问题的"优雅降级"要贯通到状态机
- **现象**：真实 LLM 生成的通用计划（旅游攻略）跑链路时，下游步骤引用上游 schema 字段失败
  （上游解析降级后键不存在/LLM 没产出声明字段），整条任务 FAILED，用户什么都拿不到。
- **修复**（三层防线）：(1) degradable 步骤 LLM 调用失败/超时自动重试一次；
  (2) 输出不满足 schema 时把校验错误喂回 LLM 重试（schema feedback retry，L2.5）；
  (3) 仍失败则降级 mock 兜底，且步骤级失败转 PARTIAL_SUCCEEDED 而非 FAILED。
- **坑**：run_task 的循环只检查 `error_code in DEGRADABLE_ERROR_CODES`，忽略了 _step_failed
  返回的 degraded 标志——降级语义要在消费端也接住，不然白返回。
- **教训**：**"优雅降级"是一个贯穿设计：生成端重试 → 解析端兜底 → 编排端降级 → 状态机 PARTIAL**，
  任何一层断了都等于没做；单步失败语义（degraded 标志）和循环消费逻辑必须成对出现。

### 44. LLM 规划上下文里混入一次性产物 → 新请求被映射到过期计划
- **现象**：build_context 列出全部场景模板，包括之前对话生成的 chat_* 一次性场景；
  GLM 会把新请求"复用"到旧计划上——绕过新计划的 fail-closed 清洗（如新加的 degradable 标记）。
- **修复**：build_context 排除 chat_*；_resolve_existing_scenario 对 chat_* 直接拒绝。
- **教训**：**给 LLM 的候选列表要区分"注册资产"和"运行时产物"**；产物混进资产库，LLM 就会把它当一等公民引用。
