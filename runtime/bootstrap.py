"""Bootstrap: create tables and import seed data on first startup."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from runtime import config
from runtime.db import SessionLocal, init_db
from runtime.models import AclRule, Customer, HarnessConfig, ScenarioTemplate, Tenant, ToolRegistry, User
from runtime.benchmark.models import BenchmarkCase


def _rows(seed: Path, name: str) -> list[dict]:
    return json.loads((seed / name).read_text(encoding="utf-8"))


def load_seed(session: Session) -> None:
    seed: Path = config.SEED_DIR

    for row in _rows(seed, "tenants.json"):
        session.add(Tenant(id=row["tenant_id"], name=row["name"], config=row["config"]))

    for row in _rows(seed, "users.json"):
        session.add(User(id=row["user_id"], tenant_id=row["tenant_id"],
                         role=row["role"], email=row["email"]))

    for row in _rows(seed, "customers.json"):
        session.add(Customer(customer_id=row["customer_id"], tenant_id=row["tenant_id"],
                             name=row["name"], risk_preference=row["risk_preference"],
                             status=row["status"]))

    for row in _rows(seed, "acl.json"):
        session.add(AclRule(tenant_id=row.get("tenant_id"), role=row["role"],
                            tool_name=row["tool_name"], action=row["action"],
                            priority=row["priority"]))

    for row in _rows(seed, "tools.json"):
        session.add(ToolRegistry(
            tool_name=row["tool_name"], version=row["version"], side_effect=row["side_effect"],
            owner=row["owner"], timeout_s=row["timeout_s"],
            business_key=row.get("business_key"),
            input_schema=row["input_schema"], output_schema=row["output_schema"],
        ))

    for path in sorted((seed / "scenarios").glob("*.json")):
        definition = json.loads(path.read_text(encoding="utf-8"))
        session.add(ScenarioTemplate(
            id=definition["scenario_id"], version=definition["version"],
            name=definition["name"], domain=definition["domain"],
            definition=definition,
            mandatory_steps=definition["mandatory_steps"],
            required_gates=definition.get("required_gates") or [],
            allowed_tools=definition["allowed_tools"],
            write_policy=definition["write_policy"],
            frozen_at=datetime.now(timezone.utc),
        ))

    for row in _rows(seed, "benchmark_cases.json"):
        # 幂等补种（老库升级也能拿到题库；已存在同 case_id+version 则跳过）
        exists = (
            session.query(BenchmarkCase)
            .filter(BenchmarkCase.case_id == row["case_id"],
                    BenchmarkCase.version == row["version"]).count()
        )
        if exists:
            continue
        session.add(BenchmarkCase(
            case_id=row["case_id"], version=row["version"], bucket=row["bucket"],
            prompt=row["prompt"], input=row["input"], expected=row["expected"],
            scenario_id=row["scenario_id"], fault_injection=row.get("fault_injection"),
        ))

    harness_dir = seed / "harness"
    if harness_dir.exists():
        for path in sorted(harness_dir.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            session.add(HarnessConfig(
                name=payload["name"], version=payload["version"], config=payload,
            ))


def run_bootstrap() -> None:
    init_db()
    with SessionLocal() as session:
        if session.query(Tenant).count() == 0:
            load_seed(session)
            session.commit()
    _sync_benchmark_cases()


def _sync_benchmark_cases() -> None:
    """题库幂等同步：老库升级（Tenant 已存在，load_seed 不再触发）也能补种新 case。"""
    with SessionLocal() as session:
        if session.query(Tenant).count() == 0:
            return  # 新库由 load_seed 一次性导入
        added = 0
        for row in _rows(Path(__file__).resolve().parents[1] / "seed", "benchmark_cases.json"):
            exists = (
                session.query(BenchmarkCase)
                .filter(BenchmarkCase.case_id == row["case_id"],
                        BenchmarkCase.version == row["version"]).count()
            )
            if exists:
                continue
            session.add(BenchmarkCase(
                case_id=row["case_id"], version=row["version"], bucket=row["bucket"],
                prompt=row["prompt"], input=row["input"], expected=row["expected"],
                scenario_id=row["scenario_id"], fault_injection=row.get("fault_injection"),
            ))
            added += 1
        if added:
            session.commit()
            log.info("benchmark cases synced: +%d", added)
