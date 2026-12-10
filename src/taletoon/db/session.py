from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
import threading

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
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
        Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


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
