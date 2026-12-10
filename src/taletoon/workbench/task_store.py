"""Stage constants and small persistence helpers shared by every workbench task."""

from __future__ import annotations

from datetime import UTC, datetime
import inspect
import time
from typing import Any

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from taletoon.db.workbench_repositories import (
    DEFAULT_WORKBENCH_EVENT_LIMIT,
    clear_workbench_task_error,
    list_workbench_task_events,
    resolve_workbench_task_hierarchy,
    update_workbench_task,
)

STAGE_VALIDATING = "validating"


STAGE_COLLECTING = "collecting"


STAGE_NORMALIZING = "normalizing"


STAGE_ANALYZING = "analyzing"


STAGE_WRITING_REPORT = "writing_report"


STAGE_COMPLETED = "completed"


PRODUCTION_STALE_SWEEP_EXCLUSIONS = ("picturebook_production_job",)


def _run_with_sqlite_lock_retry(
    database_url: str,
    operation,
    *,
    sleep=time.sleep,
):
    """Retry a fresh-session persistence operation after a transient SQLite lock."""
    if not database_url.startswith("sqlite"):
        return operation()
    for attempt in range(3):
        try:
            return operation()
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower() or attempt == 2:
                raise
            sleep(0.1 * (attempt + 1))


def _mark_running(session: Session, task_id: str) -> None:
    clear_workbench_task_error(session, task_id)
    update_workbench_task(
        session,
        task_id,
        status="running",
        started_at=datetime.now(UTC),
        bump_updated_at=True,
    )
    session.commit()


def _get_task(session: Session, task_id: str):
    from taletoon.db.workbench_repositories import get_workbench_task

    return get_workbench_task(session, task_id)


def _get_active_task(session: Session):
    from taletoon.db.workbench_repositories import get_active_workbench_task

    return get_active_workbench_task(session)


def _get_latest_task(session: Session):
    from taletoon.db.workbench_repositories import get_latest_workbench_task

    return get_latest_workbench_task(session)


def _serialize_with_events(session: Session, task) -> dict:
    from taletoon.workbench.serializers import serialize_workbench_task, serialize_workbench_task_event

    payload = serialize_workbench_task(task, session=session)
    events = list_workbench_task_events(
        session,
        task.task_id,
        limit=DEFAULT_WORKBENCH_EVENT_LIMIT,
    )
    payload["events"] = [serialize_workbench_task_event(event) for event in events]
    return payload


def _merge_workbench_event_details(*detail_sets: dict[str, Any] | None) -> dict[str, Any] | None:
    merged: dict[str, Any] = {}
    for detail_set in detail_sets:
        if not detail_set:
            continue
        for key, value in detail_set.items():
            if value is not None:
                merged[key] = value
    return merged or None


def _task_event_details(
    session: Session,
    task_id: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _merge_workbench_event_details(
        resolve_workbench_task_hierarchy(session, task_id),
        details,
    )


def _worker_supports_keyword(worker: Any, keyword: str) -> bool:
    try:
        parameters = inspect.signature(worker).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == keyword or parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters)
