"""FastAPI application factory."""
from __future__ import annotations

from fastapi import FastAPI

from runtime import config
from runtime.api.tasks import router
from runtime.api.catalog import router as catalog_router
from runtime.api.approvals_api import router as approvals_router
from runtime.api.memories_api import router as memories_router
from runtime.api.stream_api import router as stream_router
from runtime.api.benchmarks_api import router as benchmarks_router
from runtime.api.chat_api import router as chat_router
from runtime.api.settings_api import router as settings_router
from runtime.bootstrap import run_bootstrap


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Runtime", version="0.1.0")
    app.include_router(router)
    app.include_router(catalog_router)
    app.include_router(approvals_router)
    app.include_router(memories_router)
    app.include_router(stream_router)
    app.include_router(benchmarks_router)
    app.include_router(chat_router)
    app.include_router(settings_router)

    @app.on_event("startup")
    def _startup() -> None:
        run_bootstrap()
        from runtime.db import SessionLocal
        from runtime.settings import apply_settings

        with SessionLocal() as db:  # DB 设置覆盖 .env 默认值
            apply_settings(db)

    return app


app = create_app()
