# agent_runtime

企业级 Agent Runtime 平台（PRD 见 `PRD.md`）。

## 当前进度：Phase 0 已完成

通用场景模板加载 + 状态机 + 事件流 + mock deny + pause/resume/cancel。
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

# 运行测试（32 条）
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

## 内置场景（Phase 0）

- `zhang_review_no_business_approval_v1`：8 步无审批，终态 SUCCEEDED，报告 final/executed=false
- `zhang_review_v1`：9 步完整版，s6b 审批 gate 停 WAITING_APPROVAL（审批流 Phase 3）
