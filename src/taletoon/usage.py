"""Count what each production step uses from the paid providers.

Provider clients call ``record`` after a successful request: images
generated, narration characters spoken, review calls, text tokens. While a
step runs, those go into an in-memory buffer bound to that step (a context
variable, so parallel steps never mix); the step executor writes the buffer to
``provider_usage`` once the step has finished. Nothing is written from inside
a provider call, so counting can never wait on a database lock. Outside a
step (a settings check, a test), ``record`` does nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import contextvars
import logging

logger = logging.getLogger(__name__)

UNITS = ("images", "tts_chars", "reviews", "text_tokens")

_buffer: contextvars.ContextVar[list[tuple[str, str, float]] | None] = contextvars.ContextVar(
    "provider_usage_buffer", default=None
)


def record(provider: str, unit: str, amount: float) -> None:
    buffer = _buffer.get()
    if buffer is not None and amount:
        buffer.append((provider, unit, float(amount)))


@contextmanager
def collecting() -> Iterator[list[tuple[str, str, float]]]:
    entries: list[tuple[str, str, float]] = []
    token = _buffer.set(entries)
    try:
        yield entries
    finally:
        _buffer.reset(token)


def flush(database_url: str, task_id: str, node_key: str, entries: list[tuple[str, str, float]]) -> None:
    """Persist a finished step's usage. A failure here is logged, never raised."""
    if not entries:
        return
    from taletoon.db.models import ProviderUsage
    from taletoon.db.session import session_scope
    from taletoon.workbench.task_store import _run_with_sqlite_lock_retry

    def _write() -> None:
        with session_scope(database_url) as session:
            for provider, unit, amount in entries:
                session.add(
                    ProviderUsage(task_id=task_id, node_key=node_key, provider=provider, unit=unit, amount=amount)
                )

    try:
        _run_with_sqlite_lock_retry(database_url, _write)
    except Exception:  # cost reporting must not fail a production
        logger.exception("could not record provider usage for %s", node_key)


def totals(session, task_id: str) -> dict[str, float]:
    from sqlalchemy import func

    from taletoon.db.models import ProviderUsage

    rows = (
        session.query(ProviderUsage.unit, func.sum(ProviderUsage.amount))
        .filter(ProviderUsage.task_id == task_id)
        .group_by(ProviderUsage.unit)
        .all()
    )
    return {unit: float(amount or 0) for unit, amount in rows}


__all__ = ["UNITS", "collecting", "flush", "record", "totals"]
