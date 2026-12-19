"""分层记忆服务 (Phase 4, FR-27~31 / PRD 5.4 memory.*)。

- 写入: 实体+属性为逻辑主键；新内容与当前有效版本冲突时旧记录 superseded_by
  指向新行（版本链，不物理删除 FR-28），并标记 conflict 进入人工确认队列。
- 检索: 默认只取 superseded_by IS NULL 的最新有效版本 (FR-29)；强制 tenant 过滤 (FR-30)。
- 重要性: importance = f(confidence, 显式分数)；阈值默认 0.6 才进长期记忆。
"""
from __future__ import annotations

import difflib

from sqlalchemy.orm import Session

from runtime.memory.embeddings import cosine, embed
from runtime.models import Memory, utcnow

CONFLICT_SIMILARITY = 0.55   # 相似度低于该值视为冲突（内容语义差异大）
IMPORTANCE_FLOOR = 0.6       # 低于该重要性不写长期记忆（demo 阈值）


def write_memory(session: Session, *, tenant_id: str, user_id: str, entity: str,
                 attribute: str, content: str, importance: float = 0.5,
                 confidence: float = 0.8, layer: str = "long_term",
                 source_run_id: str | None = None) -> dict:
    """写入记忆；与当前有效版本冲突 -> 旧版 superseded_by 新版 + conflict 标记 (FR-28)。"""
    current = (
        session.query(Memory)
        .filter(
            Memory.tenant_id == tenant_id,
            Memory.user_id == user_id,
            Memory.layer == layer,
            Memory.entity == entity,
            Memory.attribute == attribute,
            Memory.superseded_by.is_(None),
        )
        .order_by(Memory.version.desc())
        .first()
    )
    is_conflict = False
    new_version = 1
    superseded_id = None
    if current is not None:
        new_version = current.version + 1
        similarity = difflib.SequenceMatcher(None, current.content or "", content or "").ratio()
        is_conflict = similarity < CONFLICT_SIMILARITY
        if is_conflict:
            current.conflict = True
        # 同 key 写入一律 supersede 旧版（版本链，FR-28/FR-29）
        current.superseded_by = current.id + 1
        superseded_id = current.id
    row = Memory(
        tenant_id=tenant_id, user_id=user_id, layer=layer,
        entity=entity, attribute=attribute, content=content,
        importance=max(0.0, min(1.0, importance)),
        confidence=confidence, conflict=is_conflict,
        version=new_version, source_run_id=source_run_id,
        embedding=embed(content or ""),
    )
    session.add(row)
    session.commit()
    return {"memory_id": row.id, "version": new_version, "conflict": is_conflict,
            "superseded": superseded_id}


def search_memories(session: Session, *, tenant_id: str, user_id: str | None = None,
                    entity: str | None = None, attribute: str | None = None,
                    layer: str | None = None, query: str | None = None,
                    top_k: int = 5, include_superseded: bool = False,
                    semantic: str | None = None) -> list[Memory]:
    """检索（FR-29/FR-30）：默认最新有效版本；强制 tenant 过滤。

    semantic（Phase 7）：传入自然语言查询时按 语义相似度×0.8 + importance×0.2 排序
    （pgvector-ready：切扩展后改为 embedding 列 <=> 查询向量的索引排序）。
    """
    q = session.query(Memory).filter(Memory.tenant_id == tenant_id)
    if not include_superseded:
        q = q.filter(Memory.superseded_by.is_(None))
    if user_id:
        q = q.filter(Memory.user_id == user_id)
    if entity:
        q = q.filter(Memory.entity == entity)
    if attribute:
        q = q.filter(Memory.attribute == attribute)
    if layer:
        q = q.filter(Memory.layer == layer)
    if query:
        q = q.filter(Memory.content.ilike(f"%{query}%"))
    # 召回池先按重要性排序再截断（无序池会漏掉最新/最重要记忆）
    rows = q.order_by(Memory.importance.desc(), Memory.id.desc()).limit(max(top_k * 10, 50)).all()
    if semantic:
        qvec = embed(semantic)

        def _score(row: Memory) -> float:
            return 0.8 * cosine(qvec, row.embedding) + 0.2 * (row.importance or 0.0)

        rows.sort(key=_score, reverse=True)
    else:
        rows.sort(key=lambda r: (r.importance or 0.0), reverse=True)
    return rows[:top_k]


def supersede(session: Session, memory_id: int, actor: str) -> dict:
    """人工失效（记忆管理页删除 = 软失效，PRD 11.4）。"""
    row = session.get(Memory, memory_id)
    if row is None:
        return {"ok": False, "reason": "MEMORY_NOT_FOUND"}
    row.superseded_by = row.id  # 指向自身 = 终止版本链
    session.commit()
    return {"ok": True, "memory_id": memory_id}
