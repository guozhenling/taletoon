"""Task submission, worker threads, progress events and terminal-state recording."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import threading
from typing import Any
import uuid

from sqlalchemy.orm import Session

from taletoon.config import Settings
from taletoon.db.models import WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    DEFAULT_WORKBENCH_EVENT_LIMIT,
    append_workbench_task_event,
    create_workbench_task,
    fail_stale_running_tasks,
    list_workbench_task_events,
    resolve_workbench_task_hierarchy,
    update_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
    merge_picturebook_event_details,
)
from taletoon.workbench.automatic_adapter import FairyTaleAutomaticProductionAdapter
from taletoon.workbench.automatic_support import FairyTaleAutomaticProviderSeams
from taletoon.workbench.errors import (
    TaskCancellationError,
    TaskCancelledError,
    TaskPausedError,
    _failure_stage,
    _map_error,
    _provider_diagnostic,
)
from taletoon.workbench.task_store import (
    PRODUCTION_STALE_SWEEP_EXCLUSIONS,
    STAGE_ANALYZING,
    STAGE_COMPLETED,
    STAGE_VALIDATING,
    _get_active_task,
    _get_latest_task,
    _get_task,
    _merge_workbench_event_details,
    _serialize_with_events,
    _task_event_details,
)
from taletoon.workbench.types import ProgressCallback


class TaskCoreMixin:
    """Task submission, worker threads, progress events and terminal-state recording."""

    def __init__(
        self,
        settings: Settings | None = None,
        production_node_handlers: dict[str, Any] | None = None,
        automatic_node_adapter: Any | None = None,
        automatic_provider_seams: FairyTaleAutomaticProviderSeams | None = None,
        checkpoint_hook: Any | None = None,
    ) -> None:
        self._settings = settings
        # task_id -> threading.Event, set when the worker reaches a terminal state.
        self._completion_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        # One scheduling loop per production job. A continue/accept/redraw that
        # arrives while the loop is still draining wakes that loop instead of
        # starting a second one, which would dispatch the same steps twice.
        self._production_loops: set[str] = set()
        self._production_wakeups: set[str] = set()
        self._production_node_handlers: dict[str, Any] = {}
        self._automatic_provider_seams = automatic_provider_seams or FairyTaleAutomaticProviderSeams()
        self._checkpoint_hook = checkpoint_hook
        self._automatic_node_adapter = automatic_node_adapter or FairyTaleAutomaticProductionAdapter(self)
        self._startup_recovery_checked = False
        self._register_default_production_node_handlers()
        if production_node_handlers:
            self.register_production_node_handlers(production_node_handlers)

    def register_fairy_tale_automatic_adapter(self, adapter: Any) -> None:
        """Install the service adapter used by the automatic orchestration worker."""
        self._automatic_node_adapter = adapter

    @property
    def _database_url(self) -> str:
        # Read fresh on each use so process-wide env changes (e.g. tests) take
        # effect; constructing the runner does not pin the database URL.
        return (self._settings or Settings()).database_url

    def register_production_node_handler(self, node_type: str, handler: Any) -> None:
        self._production_node_handlers[str(node_type)] = handler

    def register_production_node_handlers(self, handlers: dict[str, Any]) -> None:
        for node_type, handler in handlers.items():
            self.register_production_node_handler(node_type, handler)

    def _submit(
        self,
        *,
        task_type: str,
        input_payload: dict[str, Any],
        input_summary: dict[str, Any],
        worker: Any,
        worker_kwargs: dict[str, Any],
        kickoff_message: str,
        kickoff_details: dict[str, Any] | None = None,
    ) -> dict:
        database_url = self._database_url

        self._ensure_startup_recovery()
        # Single-active-task guard: if a task is still in flight, reattach to it
        # rather than spawning a duplicate worker (spec §9.3 "one active truth").
        with session_scope(database_url) as session:
            fail_stale_running_tasks(session, exclude_task_types=PRODUCTION_STALE_SWEEP_EXCLUSIONS)
            active = _get_active_task(session)
            if active is not None:
                return _serialize_with_events(session, active)

            task_id = uuid.uuid4().hex
            create_workbench_task(
                session,
                task_id=task_id,
                task_type=task_type,
                input_payload=input_payload,
                input_summary=input_summary,
            )
            hierarchy_details = resolve_workbench_task_hierarchy(session, task_id)
            append_workbench_task_event(
                session,
                task_id=task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message=kickoff_message,
                details=_merge_workbench_event_details(hierarchy_details, kickoff_details),
            )

        completion_event = threading.Event()
        with self._lock:
            self._completion_events[task_id] = completion_event

        thread = threading.Thread(
            target=self._worker_main,
            name=f"workbench-{task_type}-{task_id[:8]}",
            args=(task_id, task_type, worker, worker_kwargs, completion_event),
            daemon=True,
        )
        thread.start()
        return self.get_task(task_id)

    def _worker_main(
        self,
        task_id: str,
        task_type: str,
        worker: Any,
        worker_kwargs: dict[str, Any],
        completion_event: threading.Event,
    ) -> None:
        try:
            self._raise_if_cancel_requested(task_id)
            worker(task_id, **worker_kwargs)
        except TaskPausedError as exc:
            self._record_paused(task_id, str(exc) or "任务已暂停")
        except TaskCancelledError:
            self._record_cancelled(task_id)
        except Exception as exc:  # noqa: BLE001 - runner must always record a failure
            self._record_failure(task_id, exc)
        finally:
            completion_event.set()
            with self._lock:
                self._completion_events.pop(task_id, None)

    def _make_progress(
        self,
        session: Session,
        task_id: str,
        *,
        base_details: dict[str, Any] | None = None,
    ) -> ProgressCallback:
        hierarchy_details = resolve_workbench_task_hierarchy(session, task_id)

        def _emit(stage: str, level: str, message: str, details: dict | None = None) -> None:
            self._raise_if_cancel_requested(task_id)
            update_workbench_task(
                session,
                task_id,
                stage=stage,
                progress_message=message,
                status="running",
                started_at=datetime.now(UTC),
                bump_updated_at=True,
            )
            append_workbench_task_event(
                session,
                task_id,
                level=level,
                stage=stage,
                message=message,
                details=_merge_workbench_event_details(
                    hierarchy_details,
                    merge_picturebook_event_details(base_details, details),
                ),
            )
            session.commit()

        return _emit

    def _raise_if_cancel_requested(self, task_id: str) -> None:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is not None and task.cancel_requested_at is not None:
                raise TaskCancelledError("任务已取消")

    def cancel_tasks_for_project_ids(self, project_ids: list[str], timeout: float = 5.0) -> None:
        """Cancel only matching active media tasks, or fail closed before deletion."""
        if not project_ids:
            return
        from taletoon.db.workbench_repositories import ACTIVE_STATUSES, request_workbench_task_cancel

        task_ids: list[str] = []
        with session_scope(self._database_url) as session:
            active = session.query(WorkbenchTask).filter(WorkbenchTask.status.in_(ACTIVE_STATUSES)).all()
            for task in active:
                if str((task.input_payload or {}).get("project_id") or "") in project_ids:
                    request_workbench_task_cancel(session, task.task_id)
                    task_ids.append(task.task_id)
        for task_id in task_ids:
            if not self.wait_for_completion(task_id, timeout=timeout):
                raise TaskCancellationError("关联任务仍在执行，暂不能删除故事")
            task = self.get_task(task_id)
            if task is None or task["persisted_status"] not in {"cancelled", "failed", "succeeded"}:
                raise TaskCancellationError("关联任务未能安全停止，暂不能删除故事")

    def _record_success(self, task_id: str, summary: dict, report_path: Path) -> None:
        database_url = self._database_url
        with session_scope(database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message="任务已完成",
                result_payload=summary,
                artifacts={
                    "report_path": str(report_path),
                    "report_name": report_path.name,
                },
                warnings=list(summary.get("warnings") or []),
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="success",
                stage=STAGE_COMPLETED,
                message=f"报告已写入：{report_path}",
                details=_task_event_details(
                    session,
                    task_id,
                    {"report_artifact": str(report_path)},
                ),
            )

    def _record_failure(self, task_id: str, exc: Exception) -> None:
        database_url = self._database_url
        error_code, error_message, error_payload = _map_error(exc)
        error_payload = dict(error_payload or {})
        error_payload.update(_provider_diagnostic(exc))

        with session_scope(database_url) as session:
            task = _get_task(session, task_id)
            picturebook_details = None
            if task is not None:
                input_payload = dict(task.input_payload or {})
                if input_payload.get("project_id"):
                    picturebook_details = build_picturebook_event_details(
                        project_id=str(input_payload.get("project_id")),
                        generation_mode=str(input_payload.get("generation_mode") or "legacy"),
                        page_no=error_payload.get("page_no") if isinstance(error_payload, dict) else None,
                        error_code=error_code,
                    )
                if task.task_type == "series_project_setup":
                    error_payload["retryable"] = True
                    error_payload["next_action"] = "检查章节规划配置后，在系列工作台重试。"
            update_workbench_task(
                session,
                task_id,
                status="failed",
                stage=_failure_stage(error_code),
                progress_message=error_message,
                error_code=error_code,
                error_message=error_message,
                error_payload=error_payload,
                finished_at=datetime.now(UTC),
            )
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="failed_action_required",
            )
            append_workbench_task_event(
                session,
                task_id,
                level="error",
                stage=_failure_stage(error_code),
                message=error_message,
                details=_task_event_details(
                    session,
                    task_id,
                    merge_picturebook_event_details(picturebook_details, error_payload),
                ),
            )

    def _record_cancelled(self, task_id: str) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session, task_id, status="cancelled", progress_message="任务已取消", finished_at=datetime.now(UTC)
            )
            append_workbench_task_event(
                session,
                task_id,
                "info",
                STAGE_COMPLETED,
                "任务已安全取消",
                _task_event_details(session, task_id),
            )

    def _record_paused(self, task_id: str, message: str) -> None:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None:
                return
            update_workbench_task(
                session,
                task_id,
                status="paused",
                progress_message=message or task.progress_message or "任务已暂停",
                error_code=task.error_code or "production_job_paused",
                error_message=task.error_message or message or "任务已暂停",
                error_payload=task.error_payload or {},
                bump_updated_at=True,
            )
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="failed_action_required",
            )
            append_workbench_task_event(
                session,
                task_id,
                "warning",
                task.stage or STAGE_ANALYZING,
                message or task.progress_message or "任务已暂停",
                _task_event_details(session, task_id, task.error_payload or {}),
            )

    def _ensure_startup_recovery(self, *, task_id: str | None = None) -> None:
        recovered = self._recover_stale_production_jobs(task_id=task_id)
        if task_id is None:
            with self._lock:
                self._startup_recovery_checked = True
        if recovered and task_id is not None:
            with self._lock:
                self._startup_recovery_checked = True

    def get_task(self, task_id: str) -> dict | None:
        self._ensure_startup_recovery(task_id=task_id)
        with session_scope(self._database_url) as session:
            fail_stale_running_tasks(session, exclude_task_types=PRODUCTION_STALE_SWEEP_EXCLUSIONS)
            task = _get_task(session, task_id)
            if task is None:
                return None
            return _serialize_with_events(session, task)

    def get_latest_task(self) -> dict | None:
        self._ensure_startup_recovery()
        with session_scope(self._database_url) as session:
            fail_stale_running_tasks(session, exclude_task_types=PRODUCTION_STALE_SWEEP_EXCLUSIONS)
            task = _get_latest_task(session)
            if task is None:
                return None
            return _serialize_with_events(session, task)

    def list_recent_tasks(self, limit: int = 20) -> list[dict]:
        from taletoon.db.workbench_repositories import list_recent_workbench_tasks
        from taletoon.workbench.serializers import serialize_workbench_task_brief

        self._ensure_startup_recovery()
        with session_scope(self._database_url) as session:
            fail_stale_running_tasks(session, exclude_task_types=PRODUCTION_STALE_SWEEP_EXCLUSIONS)
            return [serialize_workbench_task_brief(task) for task in list_recent_workbench_tasks(session, limit)]

    def get_task_events(
        self,
        task_id: str,
        after_event_id: int | None = None,
        *,
        limit: int | None = None,
    ) -> list[dict] | None:
        from taletoon.workbench.serializers import serialize_workbench_task_event

        self._ensure_startup_recovery(task_id=task_id)
        with session_scope(self._database_url) as session:
            fail_stale_running_tasks(session, exclude_task_types=PRODUCTION_STALE_SWEEP_EXCLUSIONS)
            if _get_task(session, task_id) is None:
                return None
            events = list_workbench_task_events(
                session,
                task_id,
                after_event_id=after_event_id,
                limit=limit or DEFAULT_WORKBENCH_EVENT_LIMIT,
            )
            return [serialize_workbench_task_event(event) for event in events]

    def wait_for_completion(self, task_id: str, timeout: float = 30.0) -> bool:
        """Test helper: block until the worker for ``task_id`` reaches a terminal state."""
        with self._lock:
            event = self._completion_events.get(task_id)
        if event is not None:
            return event.wait(timeout=timeout)
        return True
