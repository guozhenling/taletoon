"""Pause / resume / retry / cancel and crash recovery for production jobs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import threading
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    STALE_AFTER_SECONDS,
    append_workbench_task_event,
    clear_workbench_task_cancel_request,
    clear_workbench_task_error,
    update_workbench_task,
)
from taletoon.workbench.errors import TaskCancelledError, TaskPausedError
from taletoon.workbench.task_store import (
    STAGE_ANALYZING,
    STAGE_VALIDATING,
    _get_task,
    _run_with_sqlite_lock_retry,
    _task_event_details,
)


class ProductionControlMixin:
    """Pause / resume / retry / cancel and crash recovery for production jobs."""

    def pause_picturebook_production_job(self, task_id: str) -> dict | None:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None or task.task_type != "picturebook_production_job":
                return None
            if task.status in {"succeeded", "failed", "cancelled"}:
                raise ValueError("任务已结束，不能暂停")
            update_workbench_task(session, task_id, status="paused", progress_message="生产任务已暂停")
            append_workbench_task_event(session, task_id, "warning", task.stage, "生产任务已暂停")
        return self.get_task(task_id)

    def resume_picturebook_production_job(self, task_id: str) -> dict | None:
        return self._restart_picturebook_production_job(task_id, include_retryable=True)

    def retry_picturebook_production_job(self, task_id: str) -> dict | None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_models import ProductionNodeStatus

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None or task.task_type != "picturebook_production_job":
                return None
            if task.status in {"succeeded", "cancelled"}:
                raise ValueError("任务当前状态不能重试")
            nodes = session.query(PicturebookProductionNode).filter_by(parent_task_id=task_id).all()
            failed_nodes = [
                node
                for node in nodes
                if node.status
                in {
                    ProductionNodeStatus.retryable_failed.value,
                    ProductionNodeStatus.blocked.value,
                }
            ]
            if not failed_nodes:
                raise ValueError("没有可重试的失败节点")
            exhausted_node_keys = [node.node_key for node in failed_nodes if node.attempt_no >= node.max_attempts]
            for node in failed_nodes:
                node.status = ProductionNodeStatus.pending.value
                node.attempt_no = 0
                node.progress_current = 0
                node.blocked_reason = None
                node.retryable = False
            update_workbench_task(session, task_id, status="running", progress_message="正在重试失败节点")
            clear_workbench_task_cancel_request(session, task_id)
            clear_workbench_task_error(session, task_id)
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="generating",
            )
            append_workbench_task_event(
                session,
                task_id,
                "info",
                STAGE_VALIDATING,
                "已开启新的失败节点执行批次",
                {
                    "node_ids": [node.node_key for node in failed_nodes],
                    "exhausted_node_ids": exhausted_node_keys,
                    "reset_attempts": True,
                },
            )
        self._start_picturebook_production_thread(task_id)
        return self.get_task(task_id)

    def _resolve_series_chapter_variant(
        self,
        session: Session,
        *,
        project_id: str,
        series_id: str,
        chapter_key: str,
        chapter_run_id: str,
        adaptation_id: str,
        episode_id: str,
        episode_no: int,
        visual_version_id: str,
    ) -> str:
        from taletoon.picturebook.production_models import normalize_delivery_config
        from taletoon.picturebook.production_repositories import (
            create_delivery_variant,
            get_series_chapter_variant,
        )

        existing = get_series_chapter_variant(
            session,
            project_id=project_id,
            chapter_run_id=chapter_run_id,
            language="en",
        )
        if existing is not None:
            return existing.delivery_variant_id
        created = create_delivery_variant(
            session,
            project_id=project_id,
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config(
                "en",
                {
                    "image_concurrency": 1,
                    "tts_concurrency": 1,
                },
            ),
            asset_reuse_policy={
                "series_chapter": True,
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": chapter_run_id,
                "adaptation_id": adaptation_id,
                "episode_id": episode_id,
                "episode_no": episode_no,
                "visual_version_id": visual_version_id,
            },
        )
        session.flush()
        return created.delivery_variant_id

    def _update_series_chapter_run_status(
        self,
        session: Session,
        task_id: str,
        *,
        status: str,
    ) -> None:
        from taletoon.story_library.series_repositories import update_chapter_run

        task = _get_task(session, task_id)
        if task is None:
            return
        chapter_run_id = str((task.input_payload or {}).get("chapter_run_id") or "")
        if not chapter_run_id:
            return
        update_chapter_run(
            session,
            run_id=chapter_run_id,
            status=status,
        )

    def cancel_picturebook_production_job(self, task_id: str) -> dict | None:
        from taletoon.db.workbench_repositories import request_workbench_task_cancel

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None or task.task_type != "picturebook_production_job":
                return None
            request_workbench_task_cancel(session, task_id)
        return self.get_task(task_id)

    def _restart_picturebook_production_job(self, task_id: str, *, include_retryable: bool) -> dict | None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_retryable

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None or task.task_type != "picturebook_production_job":
                return None
            if task.status in {"succeeded", "cancelled"}:
                raise ValueError("任务当前状态不能恢复")
            stale_before = datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS)
            updated_at = task.updated_at
            if updated_at is not None and updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=UTC)
            recovered_node_keys: list[str] = []
            if task.status == "paused" and updated_at is not None and updated_at < stale_before:
                running_nodes = (
                    session.query(PicturebookProductionNode)
                    .filter_by(
                        parent_task_id=task_id,
                        status="running",
                    )
                    .all()
                )
                for node in running_nodes:
                    if node.attempt_no >= node.max_attempts:
                        continue
                    mark_node_retryable(
                        session,
                        node,
                        blocked_reason="recovered stale running node from paused task",
                        execution_attempt=node.attempt_no,
                    )
                    recovered_node_keys.append(node.node_key)
            update_workbench_task(session, task_id, status="running", progress_message="生产任务已恢复")
            clear_workbench_task_cancel_request(session, task_id)
            clear_workbench_task_error(session, task_id)
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="generating",
            )
            append_workbench_task_event(session, task_id, "info", STAGE_VALIDATING, "生产任务已恢复")
            if recovered_node_keys:
                append_workbench_task_event(
                    session,
                    task_id,
                    "warning",
                    STAGE_VALIDATING,
                    "已恢复暂停后遗留的运行节点，准备重试",
                    {"node_keys": recovered_node_keys},
                )
        self._start_picturebook_production_thread(task_id, include_retryable=include_retryable)
        return self.get_task(task_id)

    def _start_picturebook_production_thread(self, task_id: str, *, include_retryable: bool = False) -> None:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None:
                raise ValueError("生产任务不存在")
        with self._lock:
            if task_id in self._production_loops:
                self._production_wakeups.add(task_id)
                return
            self._production_loops.add(task_id)
            completion_event = self._completion_events.setdefault(task_id, threading.Event())
        self._reset_orphaned_running_nodes(task_id)
        thread = threading.Thread(
            target=self._worker_main,
            name=f"workbench-picturebook-production-{task_id[:8]}",
            args=(
                task_id,
                "picturebook_production_job",
                self.run_production_job,
                {"job_id": task_id, "resume_retryable": include_retryable, "loop_claimed": True},
                completion_event,
            ),
            daemon=True,
        )
        thread.start()

    def _reset_orphaned_running_nodes(self, task_id: str) -> None:
        """No loop owns this job in this process, so a step still marked running was
        abandoned (a crash, or a loop that died on an error): run it again."""
        from taletoon.db.models import PicturebookProductionNode

        def _reset() -> None:
            with session_scope(self._database_url) as session:
                orphans = (
                    session.query(PicturebookProductionNode).filter_by(parent_task_id=task_id, status="running").all()
                )
                for node in orphans:
                    node.status = "pending"
                    node.attempt_no = max(int(node.attempt_no) - 1, 0)
                    node.progress_current = 0
                if orphans:
                    append_workbench_task_event(
                        session,
                        task_id,
                        "info",
                        STAGE_VALIDATING,
                        "已重新排队上次中断的步骤",
                        {"node_ids": [node.node_key for node in orphans]},
                    )

        _run_with_sqlite_lock_retry(self._database_url, _reset)

    def _is_autonomous_production_task(self, task_id: str) -> bool:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            return bool(task is not None and (task.input_payload or {}).get("autonomous"))

    def _recover_stale_production_jobs(self, *, task_id: str | None = None) -> list[str]:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.db.workbench_repositories import summarize_workbench_child_progress
        from taletoon.picturebook.production_repositories import mark_node_failed, mark_node_retryable

        stale_before = datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS)
        with session_scope(self._database_url) as session:
            stmt = (
                select(WorkbenchTask)
                .where(WorkbenchTask.task_type == "picturebook_production_job")
                .where(WorkbenchTask.status == "running")
                .where(WorkbenchTask.updated_at.is_not(None))
                .where(WorkbenchTask.updated_at < stale_before)
                .order_by(WorkbenchTask.id.asc())
            )
            if task_id is not None:
                stmt = stmt.where(WorkbenchTask.task_id == task_id)
            stale_tasks = session.execute(stmt).scalars().all()
            recovered_task_ids: list[str] = []

            for task in stale_tasks:
                running_nodes = (
                    session.execute(
                        select(PicturebookProductionNode)
                        .where(PicturebookProductionNode.parent_task_id == task.task_id)
                        .where(PicturebookProductionNode.status == "running")
                        .order_by(PicturebookProductionNode.id.asc())
                    )
                    .scalars()
                    .all()
                )

                recovered_nodes: list[dict[str, Any]] = []
                for node in running_nodes:
                    execution_attempt = max(int(node.attempt_no), 1)
                    decision = {
                        "node_key": node.node_key,
                        "node_type": node.node_type,
                        "attempt": execution_attempt,
                        "max_attempts": node.max_attempts,
                    }
                    if execution_attempt < node.max_attempts:
                        reason = f"任务恢复时将运行中的节点标记为可重试（第 {execution_attempt}/{node.max_attempts} 次尝试）。"
                        mark_node_retryable(
                            session,
                            node,
                            blocked_reason=reason,
                            execution_attempt=execution_attempt,
                        )
                        decision["retryable"] = True
                        decision["decision"] = "retryable_failed"
                    else:
                        reason = (
                            f"任务恢复时发现节点已耗尽重试次数（第 {execution_attempt}/{node.max_attempts} 次尝试）。"
                        )
                        mark_node_failed(
                            session,
                            node,
                            blocked_reason=reason,
                            execution_attempt=execution_attempt,
                        )
                        decision["retryable"] = False
                        decision["decision"] = "blocked"
                    recovered_nodes.append(decision)
                    append_workbench_task_event(
                        session,
                        task.task_id,
                        level="warning",
                        stage=node.node_type,
                        message=f"已恢复节点 {node.node_key}",
                        details=_task_event_details(session, task.task_id, decision),
                    )

                progress = summarize_workbench_child_progress(session, task.task_id) or {
                    "counts": {"total": 0},
                    "failure_node_ids": [],
                    "retryable_node_ids": [],
                }
                payload = {
                    "job_id": task.task_id,
                    "stale_updated_at": task.updated_at.isoformat() if task.updated_at else None,
                    "recovered_at": datetime.now(UTC).isoformat(),
                    "recovered_nodes": recovered_nodes,
                    "recovered_node_count": len(running_nodes),
                    "failure_node_ids": list(progress.get("failure_node_ids") or []),
                    "retryable_node_ids": list(progress.get("retryable_node_ids") or []),
                    "counts": progress.get("counts") or {},
                    "remediation": "请恢复任务，仅重新调度 pending 或可重试节点。",
                }
                message = "检测到生产任务中断，已保留成功节点并暂停等待恢复。"
                update_workbench_task(
                    session,
                    task.task_id,
                    status="paused",
                    progress_message=message,
                    error_code="production_job_recovered",
                    error_message=message,
                    error_payload=payload,
                    bump_updated_at=True,
                )
                self._update_series_chapter_run_status(
                    session,
                    task.task_id,
                    status="failed_action_required",
                )
                append_workbench_task_event(
                    session,
                    task.task_id,
                    level="warning",
                    stage=task.stage or STAGE_ANALYZING,
                    message=message,
                    details=_task_event_details(session, task.task_id, payload),
                )
                recovered_task_ids.append(task.task_id)

            return recovered_task_ids

    def _checkpoint_production_task(self, task_id: str, *, phase: str) -> None:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None:
                raise ValueError(f"production job {task_id} 不存在")
            if task.cancel_requested_at is not None or task.status == "cancelled":
                raise TaskCancelledError("任务已取消")
            if task.status == "paused":
                raise TaskPausedError(task.error_message or task.progress_message or "任务已暂停")
        if self._checkpoint_hook is not None:
            self._checkpoint_hook(task_id, phase)
            with session_scope(self._database_url) as session:
                task = _get_task(session, task_id)
                if task is None:
                    raise ValueError(f"production job {task_id} 不存在")
                if task.cancel_requested_at is not None or task.status == "cancelled":
                    raise TaskCancelledError("任务已取消")
                if task.status == "paused":
                    raise TaskPausedError(task.error_message or task.progress_message or "任务已暂停")
