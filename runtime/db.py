"""Database setup: SQLAlchemy engine/session (SQLite for Phase 0, Postgres-ready)."""
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from runtime import config


class Base(DeclarativeBase):
    pass


_connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, connect_args=_connect_args, future=True)

if config.DATABASE_URL.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _sqlite_pragma(dbapi_conn, _record):
        """WAL + busy_timeout: executor 线程与 API 线程并发读写不互斥卡死。"""
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from runtime import models  # noqa: F401  (register models)
    from runtime.orchestrator import reliability  # noqa: F401  (Phase 2 tables)
    from runtime.approval import models as approval_models  # noqa: F401  (Phase 3 tables)
    from runtime.benchmark import models as benchmark_models  # noqa: F401  (Phase 6 tables)

    Base.metadata.create_all(engine)
