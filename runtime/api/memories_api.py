"""记忆管理 API (Phase 4, FR-31 / PRD 11.4): 列表/新增/编辑/失效/历史版本。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.db import get_db
from runtime.memory.service import search_memories, supersede, write_memory
from runtime.models import Memory

router = APIRouter(prefix="/api/v1/memories", tags=["memories"])


@router.get("")
def list_memories(entity: str | None = None, attribute: str | None = None,
                  query: str | None = None, include_superseded: bool = False,
                  top_k: int = 50, identity: Identity = Depends(get_identity),
                  db: Session = Depends(get_db)):
    rows = search_memories(db, tenant_id=identity.tenant_id, entity=entity,
                           attribute=attribute, query=query, top_k=top_k,
                           include_superseded=include_superseded)
    return {
        "memories": [
            {
                "memory_id": m.id, "layer": m.layer, "entity": m.entity,
                "attribute": m.attribute, "content": m.content,
                "importance": m.importance, "confidence": m.confidence,
                "conflict": m.conflict, "version": m.version,
                "superseded_by": m.superseded_by, "source_run_id": m.source_run_id,
                "created_at": m.created_at,
            }
            for m in rows
        ]
    }


class MemoryCreate(BaseModel):
    entity: str
    attribute: str
    content: str
    importance: float = 0.5
    confidence: float = 0.8


@router.post("")
def create_memory(body: MemoryCreate, identity: Identity = Depends(get_identity),
                  db: Session = Depends(get_db)):
    result = write_memory(db, tenant_id=identity.tenant_id, user_id=identity.user_id,
                          entity=body.entity, attribute=body.attribute,
                          content=body.content, importance=body.importance,
                          confidence=body.confidence)
    return result


class MemoryPatch(BaseModel):
    content: str | None = None
    supersede: bool = False  # true = 软失效


@router.patch("/{memory_id}")
def patch_memory(memory_id: int, body: MemoryPatch,
                 identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    row = db.get(Memory, memory_id)
    if row is None or row.tenant_id != identity.tenant_id:
        raise HTTPException(404, "MEMORY_NOT_FOUND")
    if body.supersede:
        return supersede(db, memory_id, identity.user_id)
    if body.content is not None:
        # 编辑 = 写新版本（保留版本链）
        result = write_memory(db, tenant_id=identity.tenant_id, user_id=row.user_id,
                              entity=row.entity, attribute=row.attribute,
                              content=body.content, importance=row.importance,
                              confidence=1.0)  # 人工编辑置信度 1.0
        return result
    raise HTTPException(400, "EMPTY_PATCH")


@router.get("/{memory_id}/history")
def memory_history(memory_id: int, identity: Identity = Depends(get_identity),
                   db: Session = Depends(get_db)):
    row = db.get(Memory, memory_id)
    if row is None or row.tenant_id != identity.tenant_id:
        raise HTTPException(404, "MEMORY_NOT_FOUND")
    rows = (
        db.query(Memory)
        .filter(Memory.tenant_id == identity.tenant_id,
                Memory.entity == row.entity, Memory.attribute == row.attribute)
        .order_by(Memory.version.asc())
        .all()
    )
    return {
        "entity": row.entity, "attribute": row.attribute,
        "history": [
            {"memory_id": m.id, "version": m.version, "content": m.content,
             "conflict": m.conflict, "superseded_by": m.superseded_by,
             "source_run_id": m.source_run_id, "created_at": m.created_at}
            for m in rows
        ],
    }
