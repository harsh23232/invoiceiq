"""SQLAlchemy engine/session setup. SQLite foreign keys are enforced on every connection."""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def create_db_engine(url: str, busy_timeout_seconds: float = 30.0) -> Engine:
    parsed = make_url(url)
    is_sqlite = parsed.get_backend_name() == "sqlite"
    if is_sqlite and parsed.database and parsed.database != ":memory:":
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    # background workers, event writers and SSE readers share the file: wait for the single writer lock
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": busy_timeout_seconds}
                           if is_sqlite else {})
    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
    finally:
        session.close()


# ---------------------------------------------------------------------------- write transactions
_WRITE_LOCK = threading.Lock()


@contextmanager
def write_transaction(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Serialised read-check-write transaction for financial commitments.

    * an in-process lock serialises decision commits from this application's threads;
    * on SQLite, BEGIN IMMEDIATE takes the database write lock BEFORE anything is read, so a
      second process cannot interleave between the final duplicate / balance checks and the
      commit (it waits, then sees the committed state);
    * commit on success, rollback on any exception (nothing partial is ever written).
    """
    with _WRITE_LOCK:
        session = factory()
        try:
            if session.get_bind().dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()
