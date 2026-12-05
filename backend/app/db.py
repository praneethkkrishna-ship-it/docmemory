"""Database engine / session handling.

Production and Docker use PostgreSQL (full-text search via a generated tsvector
column + GIN index, created by Alembic). A SQLite engine is accepted ONLY for
the test-suite / sandbox runs where PostgreSQL is not installed; in that case
search uses SQLite FTS5 (see app/search.py). The active backend is reported by
GET /api/health so it is never ambiguous.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def init_engine(url: str) -> Engine:
    global _engine, _SessionLocal
    # API threads + worker jobs share the pool; jobs release their connection before every AI call
    kwargs: dict = {"pool_pre_ping": True, "future": True, "pool_size": 10, "max_overflow": 20}
    if url.startswith("sqlite"):
        kwargs = {"connect_args": {"check_same_thread": False}}
    engine = create_engine(url, **kwargs)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # enforce ON DELETE CASCADE in SQLite
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    _engine = engine
    _SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    return engine


def get_engine() -> Engine:
    if _engine is None:
        from .config import get_settings
        init_engine(get_settings().database_url.get_secret_value())
    assert _engine is not None
    return _engine


def SessionLocal() -> Session:
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def create_sqlite_schema(engine: Engine) -> None:
    """Test/sandbox only: create tables + FTS5 index in SQLite.

    PostgreSQL schemas are created exclusively through Alembic migrations.
    """
    from . import models  # noqa: F401  (register tables)

    assert engine.dialect.name == "sqlite"
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text(
            "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5("
            "content, entry_id UNINDEXED, tokenize='porter unicode61')"
        ))
        c.execute(text(
            "CREATE TRIGGER IF NOT EXISTS search_entries_ai AFTER INSERT ON search_entries BEGIN "
            "INSERT INTO search_fts(content, entry_id) VALUES (new.content, new.id); END"
        ))
        c.execute(text(
            "CREATE TRIGGER IF NOT EXISTS search_entries_ad AFTER DELETE ON search_entries BEGIN "
            "DELETE FROM search_fts WHERE entry_id = old.id; END"
        ))
        c.execute(text(
            "CREATE TRIGGER IF NOT EXISTS search_entries_au AFTER UPDATE ON search_entries BEGIN "
            "DELETE FROM search_fts WHERE entry_id = old.id; "
            "INSERT INTO search_fts(content, entry_id) VALUES (new.content, new.id); END"
        ))
