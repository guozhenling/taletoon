from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
import threading

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base

_SCHEMA_INIT_LOCK = threading.Lock()


def create_db_engine(database_url: str) -> Engine:
    if database_url.startswith("sqlite") and ":///" in database_url:
        database_path = database_url.split("///", 1)[1]
        if database_path and database_path != ":memory:":
            Path(database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(database_url)

    # Local dev runs the worker thread (writes) and the polling API (reads)
    # against the same SQLite file. Default rollback-journal blocks readers
    # during writes; WAL + busy_timeout keeps polling responsive under writes.
    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            # Provider calls are intentionally outside write transactions, but
            # a short wait still smooths over adjacent task/event commits.
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

    return engine


def create_session_factory(database_url: str) -> sessionmaker[Session]:
    engine = create_db_engine(database_url)
    # Background workbench threads and request handlers can initialize the same
    # SQLite database concurrently. SQLite does not serialize CREATE TABLE IF
    # NOT EXISTS reliably across separate connections, so guard local startup.
    with _SCHEMA_INIT_LOCK:
        _create_schema(engine)
    return sessionmaker(bind=engine)


def _create_schema(engine: Engine) -> None:
    """Create missing tables, tolerating another process doing the same.

    The in-process lock does not cover a second process (e.g. a parallel test
    worker or a CLI job) racing on the same SQLite file; if it wins between our
    existence check and CREATE TABLE, simply re-run the idempotent check.
    """
    try:
        Base.metadata.create_all(engine)
    except OperationalError as exc:
        if "already exists" not in str(exc):
            raise
        Base.metadata.create_all(engine)


@contextmanager
def session_scope(database_url: str) -> Generator[Session, None, None]:
    session_factory = create_session_factory(database_url)
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
