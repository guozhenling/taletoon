"""Safe read-modify-write of JSON columns when several workers write the same row.

Production steps run in parallel, and some of them rewrite a whole JSON column
(a delivery report, a task's payload). If two transactions read the column,
change it in Python and write it back, the second write silently drops the
first one's change.

``lock_row`` prevents that: it takes the row's write lock first (a no-op
UPDATE; SQLite holds the database write lock until commit, Postgres locks the
row), then re-reads the latest committed values. Writers queue instead of
overwriting each other. Hold the lock briefly: commit soon after.
"""

from __future__ import annotations

from typing import Any, TypeVar

from sqlalchemy import update
from sqlalchemy.orm import Session

M = TypeVar("M")


def lock_row(session: Session, model: type[M], **filters: Any) -> M | None:
    """Lock one row for writing and return it with its latest committed state."""
    if not filters:
        raise ValueError("lock_row needs at least one filter")
    key_column = getattr(model, next(iter(filters)))
    statement = update(model).values({key_column: key_column}).execution_options(synchronize_session=False)
    for name, value in filters.items():
        statement = statement.where(getattr(model, name) == value)
    session.execute(statement)
    return session.query(model).populate_existing().filter_by(**filters).one_or_none()


def merge_json(session: Session, model: type[M], column: str, updates: dict[str, Any], **filters: Any) -> M | None:
    """Lock the row, then set ``updates`` keys in its JSON ``column``, keeping every other key."""
    row = lock_row(session, model, **filters)
    if row is not None:
        setattr(row, column, {**dict(getattr(row, column) or {}), **updates})
        session.flush()
    return row
