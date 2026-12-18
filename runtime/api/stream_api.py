"""SSE 实时流 (Phase 5, FR-41/FR-46 / PRD 9.2)。

- id: seq 单调递增；重连按 Last-Event-ID 补发 (seq > last, exclusive)
- 查询强制 run_id + tenant 过滤，不串任务 (FR-46)
- Nginx 场景需关闭 buffering；本地 uvicorn 直连无需处理
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.db import SessionLocal, get_db
from runtime.models import Task, TraceEvent

router = APIRouter(prefix="/api/v1/tasks", tags=["stream"])

POLL_INTERVAL_S = 0.4


def _format_sse(event: TraceEvent) -> str:
    data = json.dumps({
        "run_id": event.run_id, "seq": event.seq, "step_id": event.step_id,
        "type": event.type, "payload": event.payload, "ts": event.created_at.isoformat(),
    }, ensure_ascii=False, default=str)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {data}\n\n"


@router.get("/{run_id}/stream")
async def stream_task(run_id: str, last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
                      after: int | None = None, identity: Identity = Depends(get_identity),
                      db: Session = Depends(get_db)):
    task = db.get(Task, run_id)
    if task is None or task.tenant_id != identity.tenant_id:
        raise HTTPException(404, "TASK_NOT_FOUND")

    # Last-Event-ID 优先（断线重连），其次 ?after=seq
    start_seq = 0
    if last_event_id and last_event_id.isdigit():
        start_seq = int(last_event_id)
    elif after:
        start_seq = int(after)

    async def event_gen():
        last_seq = start_seq
        idle_rounds = 0
        while True:
            session = SessionLocal()
            try:
                rows = (
                    session.query(TraceEvent)
                    .filter(
                        TraceEvent.tenant_id == identity.tenant_id,
                        TraceEvent.run_id == run_id,
                        TraceEvent.seq > last_seq,
                    )
                    .order_by(TraceEvent.seq.asc())
                    .limit(100)
                    .all()
                )
            finally:
                session.close()
            if rows:
                idle_rounds = 0
                for e in rows:
                    last_seq = e.seq
                    yield _format_sse(e)
            else:
                idle_rounds += 1
                # 终态后留 3 轮确认无新事件，随后结束流
                task_now = SessionLocal()
                try:
                    t = task_now.get(Task, run_id)
                    status = t.status if t else "GONE"
                finally:
                    task_now.close()
                if status in ("SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED") and idle_rounds >= 3:
                    yield f"event: stream_end\ndata: {{\"run_id\": \"{run_id}\", \"last_seq\": {last_seq}}}\n\n"
                    return
            await asyncio.sleep(POLL_INTERVAL_S)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",  # Nginx 不缓冲
    })
