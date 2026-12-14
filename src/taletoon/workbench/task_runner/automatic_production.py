"""End-to-end automatic fairy-tale production orchestration."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import threading
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy import update as sqlalchemy_update
from sqlalchemy.orm import Session

from taletoon.db.models import WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    clear_workbench_task_cancel_request,
    clear_workbench_task_error,
    create_workbench_task,
    fail_stale_running_tasks,
    update_workbench_task,
)
from taletoon.workbench.automatic_support import (
    _AUTOMATIC_SUBMISSION_LOCK,
    _automatic_current_stage,
    _automatic_node_event_type,
    _automatic_state_result,
    _automatic_submission_response,
    _automatic_submission_stage_is_allowed,
    _automatic_task_is_owned,
)
from taletoon.workbench.errors import AutomaticTaskConflictError, AutomaticTaskNotFoundError
from taletoon.workbench.task_store import STAGE_COMPLETED, STAGE_VALIDATING, _get_task, _serialize_with_events


class AutomaticProductionMixin:
    """End-to-end automatic fairy-tale production orchestration."""

    def submit_fairy_tale_automatic_production(
        self,
        *,
        scope: str,
        series_id: str,
        chapter_key: str,
        config: dict[str, Any] | None = None,
    ) -> dict:
        """Queue the dependency-aware fairy-tale automation state machine."""
        from taletoon.picturebook.fairy_tale_automation import (
            AutomationScope,
            AutomationTaskSnapshot,
            dump_automation_task_snapshot,
        )

        normalized_scope = str(scope or "").strip().lower()
        if normalized_scope not in {item.value for item in AutomationScope}:
            raise ValueError("自动生产 scope 只支持 chapter 或 full_series")
        series_id = str(series_id or "").strip()
        chapter_key = str(chapter_key or "").strip()
        if not series_id or not chapter_key:
            raise ValueError("series_id 和 chapter_key 不能为空")
        if config is not None and not isinstance(config, dict):
            raise ValueError("自动生产 config 必须是对象")
        config = dict(config or {})
        context = self._resolve_fairy_tale_automatic_context(
            scope=normalized_scope,
            series_id=series_id,
            chapter_key=chapter_key,
        )
        config_hash = hashlib.sha256(
            json.dumps(config, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()
        snapshot = AutomationTaskSnapshot.model_validate(
            {
                "project_id": context["project_id"],
                "scope": normalized_scope,
                "story_version_id": context["story_version_id"],
                "adaptation_id": context.get("adaptation_id"),
                "episode_id": context.get("episode_id"),
                "visual_version_id": context.get("visual_version_id"),
                "chapter_keys": context.get("chapter_keys") or [chapter_key],
                "chapter_locks": context.get("chapter_locks") or {},
                "production_config": config,
                "config_hash": config_hash,
                "concurrency": config.get("concurrency", 2),
                "retry_limit": config.get("retry_limit", 3),
            }
        )
        task_payload = {
            "autonomous": True,
            "series_chapter": True,
            "series_id": series_id,
            "chapter_key": chapter_key,
            "scope": normalized_scope,
            "project_id": context["project_id"],
            "story_version_id": context["story_version_id"],
            "adaptation_id": context.get("adaptation_id"),
            "episode_id": context.get("episode_id"),
            "visual_version_id": context.get("visual_version_id"),
            "delivery_variant_id": context.get("delivery_variant_id"),
            "config_hash": config_hash,
            "automation_snapshot": dump_automation_task_snapshot(snapshot),
        }
        with self._lock, _AUTOMATIC_SUBMISSION_LOCK:
            with session_scope(self._database_url) as session:
                if self._database_url.startswith("sqlite"):
                    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                fail_stale_running_tasks(session)
                existing = (
                    session.execute(
                        select(WorkbenchTask)
                        .where(WorkbenchTask.task_type == "fairy_tale_automatic_production")
                        .where(WorkbenchTask.status.in_(("queued", "running")))
                        .order_by(WorkbenchTask.submitted_at.desc(), WorkbenchTask.id.desc())
                    )
                    .scalars()
                    .all()
                )
                for candidate in existing:
                    payload = dict(candidate.input_payload or {})
                    if not _automatic_task_is_owned(candidate.task_type, payload):
                        continue
                    if all(
                        payload.get(key) == task_payload.get(key)
                        for key in ("series_id", "chapter_key", "scope", "story_version_id", "config_hash")
                    ):
                        return _automatic_submission_response(_serialize_with_events(session, candidate), task_payload)

                task_id = uuid.uuid4().hex
                create_workbench_task(
                    session,
                    task_id=task_id,
                    task_type="fairy_tale_automatic_production",
                    input_payload=task_payload,
                    input_summary={
                        "series_id": series_id,
                        "chapter_key": chapter_key,
                        "scope": normalized_scope,
                        "story_version_id": context["story_version_id"],
                        "config_hash": config_hash,
                    },
                )
                append_workbench_task_event(
                    session,
                    task_id,
                    level="info",
                    stage=STAGE_VALIDATING,
                    message="任务已创建，等待后台执行童话自动生产",
                    details={
                        "scope": normalized_scope,
                        "series_id": series_id,
                        "chapter_key": chapter_key,
                        "story_version_id": context["story_version_id"],
                        "config_hash": config_hash,
                    },
                )
        self._start_fairy_tale_automatic_thread(task_id)
        return _automatic_submission_response(self.get_task(task_id) or {"task_id": task_id}, task_payload)

    def _resolve_fairy_tale_automatic_context(self, *, scope: str, series_id: str, chapter_key: str) -> dict[str, Any]:
        from taletoon.picturebook.series_production import get_chapter_continue_target
        from taletoon.story_library.series_repositories import list_series_chapters
        from taletoon.story_library.source_resolver import resolve_story_library_source

        with session_scope(self._database_url) as session:
            target = get_chapter_continue_target(session, series_id=series_id, chapter_key=chapter_key)
            if not _automatic_submission_stage_is_allowed(target.stage):
                raise ValueError(f"章节尚未通过自动生产门禁：{target.next_action}")
            source = resolve_story_library_source(session, chapter_key)
            story_version_id = str(
                (source.source_version if source is not None else None) or target.adaptation_id or ""
            )
            if not story_version_id:
                raise ValueError("童话故事版本不存在或已过期")
            chapter_keys = [chapter_key]
            if scope == "full_series":
                chapter_keys = [
                    chapter.chapter_key for chapter in list_series_chapters(session, series_id=series_id)
                ] or [chapter_key]
            variant_id = None
            if target.adaptation_id and target.episode_id and target.visual_version_id:
                variant_id = self._resolve_series_chapter_variant(
                    session,
                    project_id=target.project_id,
                    series_id=series_id,
                    chapter_key=chapter_key,
                    chapter_run_id=target.run_id,
                    adaptation_id=str(target.adaptation_id),
                    episode_id=str(target.episode_id),
                    episode_no=target.episode_no,
                    visual_version_id=str(target.visual_version_id),
                )
            chapter_locks = {}
            for key in chapter_keys:
                chapter_target = get_chapter_continue_target(session, series_id=series_id, chapter_key=key)
                chapter_variant = None
                if chapter_target.adaptation_id and chapter_target.episode_id and chapter_target.visual_version_id:
                    chapter_variant = self._resolve_series_chapter_variant(
                        session,
                        project_id=chapter_target.project_id,
                        series_id=series_id,
                        chapter_key=key,
                        chapter_run_id=chapter_target.run_id,
                        adaptation_id=str(chapter_target.adaptation_id),
                        episode_id=str(chapter_target.episode_id),
                        episode_no=chapter_target.episode_no,
                        visual_version_id=str(chapter_target.visual_version_id),
                    )
                if chapter_target.adaptation_id or chapter_target.episode_id or chapter_target.visual_version_id:
                    chapter_locks[key] = {
                        "adaptation_id": chapter_target.adaptation_id,
                        "episode_id": chapter_target.episode_id,
                        "visual_version_id": chapter_target.visual_version_id,
                        "delivery_variant_id": chapter_variant,
                    }
            return {
                "project_id": target.project_id,
                "story_version_id": story_version_id,
                "adaptation_id": target.adaptation_id,
                "episode_id": target.episode_id,
                "visual_version_id": target.visual_version_id,
                "delivery_variant_id": variant_id,
                "chapter_keys": chapter_keys,
                "chapter_locks": chapter_locks,
            }

    def _start_fairy_tale_automatic_thread(self, task_id: str, *, resume_target: str | None = None) -> None:
        with session_scope(self._database_url) as session:
            if _get_task(session, task_id) is None:
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
        with self._lock:
            completion_event = threading.Event()
            self._completion_events[task_id] = completion_event
        thread = threading.Thread(
            target=self._worker_main,
            name=f"workbench-fairy-tale-automatic-{task_id[:8]}",
            args=(
                task_id,
                "fairy_tale_automatic_production",
                self._run_fairy_tale_automatic_production,
                {"resume_target": resume_target},
                completion_event,
            ),
            daemon=True,
        )
        thread.start()

    def _run_fairy_tale_automatic_production(self, task_id: str, *, resume_target: str | None = None) -> None:
        from taletoon.picturebook.fairy_tale_automation import (
            advance_automation,
            build_automation_plan,
            canonicalize_automation_plan,
            load_automation_task_result,
            load_automation_task_snapshot,
            register_automation_task,
        )

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None:
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
            payload = dict(task.input_payload or {})
            if not _automatic_task_is_owned(task.task_type, payload):
                return
            snapshot = load_automation_task_snapshot(payload.get("automation_snapshot") or payload)
            persisted_result = dict(task.result_payload or {})
            automation_result = dict(persisted_result.get("automation_result") or {})
            if "retry_history" not in automation_result:
                automation_result["retry_history"] = persisted_result.get("retry_history") or []
            result = load_automation_task_result(automation_result)
        if self._automatic_node_adapter is None:
            raise RuntimeError("童话自动生产执行器未配置")
        plan = None
        if hasattr(snapshot, "scope") and hasattr(snapshot, "chapter_keys"):
            if result.planned_nodes:
                plan = canonicalize_automation_plan(result.planned_nodes)
            else:
                plan = build_automation_plan(snapshot.scope, snapshot.chapter_keys[0], snapshot)
                with session_scope(self._database_url) as seed_session:
                    plan = self._seed_and_bind_automatic_plan(
                        seed_session,
                        task_id=task_id,
                        snapshot=snapshot,
                        plan=plan,
                    )
        state = register_automation_task(
            task_id,
            snapshot,
            adapter=self._automatic_node_adapter,
            **({"plan": plan} if plan is not None else {}),
            result=result,
        )

        with session_scope(self._database_url) as running_session:
            clear_workbench_task_error(running_session, task_id)
            started = running_session.execute(
                sqlalchemy_update(WorkbenchTask)
                .where(WorkbenchTask.task_id == task_id)
                .where(WorkbenchTask.status == "queued")
                .values(
                    status="running",
                    started_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
            if started.rowcount != 1:
                return
            append_workbench_task_event(
                running_session,
                task_id,
                level="info",
                stage="running",
                message="童话自动生产已开始执行",
                details={"event_type": "running"},
            )
            running_session.commit()

        def persist_progress(node, current_state) -> None:
            if node.status in {"succeeded", "skipped"} and node.node_type in {
                "planning_story",
                "planning_storyboard",
                "preparing_characters",
            }:
                self._refresh_automatic_planning_state(
                    task_id,
                    current_state,
                    chapter_key=node.chapter_key,
                    completed_stage=node.node_type,
                )
            result_payload = _automatic_state_result(current_state)
            self._persist_automatic_state(task_id, current_state, result_payload)
            event_type = _automatic_node_event_type(node, current_state)
            failed = event_type == "failed"
            with session_scope(self._database_url) as progress_session:
                update_workbench_task(
                    progress_session,
                    task_id,
                    status="running",
                    stage=node.node_type,
                    progress_message=f"正在执行 {node.node_type}",
                    result_payload=result_payload,
                )
                append_workbench_task_event(
                    progress_session,
                    task_id,
                    level="error" if failed else "info",
                    stage=node.node_type,
                    message=(f"自动生产节点失败：{node.node_type}" if failed else f"自动生产节点：{node.node_type}"),
                    details={
                        "event_type": event_type,
                        "node_id": node.node_id,
                        "node_type": node.node_type,
                        "chapter_key": node.chapter_key,
                        "status": node.status,
                        "attempt": node.attempts,
                        "recovery_targets": result_payload["automation_result"]["recovery_targets"],
                    },
                )

        def paused() -> bool:
            with session_scope(self._database_url) as check_session:
                current = _get_task(check_session, task_id)
                return bool(current is None or current.status == "paused")

        state = advance_automation(
            task_id,
            state=state,
            recovery_target=resume_target,
            cancel_requested=paused,
            progress=persist_progress,
        )
        result_payload = _automatic_state_result(state)
        self._persist_automatic_state(task_id, state, result_payload)
        with session_scope(self._database_url) as session:
            if state.status == "completed":
                update_workbench_task(
                    session,
                    task_id,
                    status="succeeded",
                    stage=STAGE_COMPLETED,
                    progress_message="童话自动生产已完成",
                    result_payload=result_payload,
                    finished_at=datetime.now(UTC),
                )
                append_workbench_task_event(session, task_id, "success", STAGE_COMPLETED, "童话自动生产已完成")
            else:
                update_workbench_task(
                    session,
                    task_id,
                    status="paused",
                    stage=_automatic_current_stage(state),
                    progress_message="童话自动生产已暂停，等待控制操作",
                    result_payload=result_payload,
                )
                append_workbench_task_event(
                    session,
                    task_id,
                    "warning",
                    _automatic_current_stage(state),
                    "童话自动生产已暂停",
                    {"status": state.status},
                )

    def _seed_and_bind_automatic_plan(
        self, session: Session, *, task_id: str, snapshot: Any, plan: list[Any]
    ) -> list[Any]:
        """Create real chapter production rows before the abstract worker starts."""
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.fairy_tale_automation import bind_automation_plan_to_production_nodes
        from taletoon.picturebook.production_graph import build_series_chapter_graph
        from taletoon.picturebook.production_repositories import create_or_get_node

        task = _get_task(session, task_id)
        if task is None:
            raise ValueError("自动生产任务不存在")
        all_bound = list(plan)
        for chapter_key in snapshot.chapter_keys:
            lock = snapshot.chapter_locks.get(chapter_key)
            if lock is None or not lock.delivery_variant_id:
                # A task may be submitted from project/planning setup. Keep its
                # abstract plan persisted and bind media only after the review
                # locks exist; the validating node will fail closed if execution
                # is attempted with a partially locked production snapshot.
                continue
            nodes = build_series_chapter_graph(
                session,
                series_id=str((task.input_payload or {}).get("series_id") or ""),
                chapter_key=chapter_key,
                variant_id=lock.delivery_variant_id,
            )
            for node in nodes:
                create_or_get_node(session, task_id, node, delivery_variant_id=lock.delivery_variant_id)
            rows = (
                session.query(PicturebookProductionNode)
                .filter_by(
                    parent_task_id=task_id,
                    delivery_variant_id=lock.delivery_variant_id,
                )
                .all()
            )
            chapter_nodes = [node for node in plan if node.chapter_key == chapter_key]
            bound = bind_automation_plan_to_production_nodes(chapter_nodes, rows)
            by_id = {node.node_id: node for node in bound}
            all_bound = [
                by_id.get(node.node_id, node) if node.chapter_key == chapter_key else node for node in all_bound
            ]
        session.commit()
        return all_bound

    def _refresh_automatic_planning_state(
        self, task_id: str, state: Any, *, chapter_key: str, completed_stage: str
    ) -> None:
        """Refresh planning locks and media bindings after a planning handler.

        Planning handlers are allowed to create the adaptation, episode, visual
        version, pages, and chapter graph. The automation snapshot is immutable
        by design, so the worker must explicitly replace its runtime snapshot
        and rebind the abstract media stages before they become runnable.
        """
        from taletoon.picturebook.fairy_tale_automation import AutomationChapterLock
        from taletoon.picturebook.series_production import get_chapter_continue_target

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is None:
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
            payload = dict(task.input_payload or {})
            series_id = str(payload.get("series_id") or "")
            if not series_id:
                raise ValueError("自动生产任务缺少 series_id，无法刷新规划锁")
            target = get_chapter_continue_target(session, series_id=series_id, chapter_key=chapter_key)
            planning_records_ready = all(
                str(value or "").strip()
                for value in (
                    target.adaptation_id,
                    target.episode_id,
                    target.visual_version_id,
                )
            )
            if completed_stage == "preparing_characters" and not planning_records_ready:
                raise ValueError(f"章节 {chapter_key} 的 adaptation、episode 或 visual 记录缺失，不能进入媒体生产")
            variant_id = None
            if planning_records_ready:
                variant_id = self._resolve_series_chapter_variant(
                    session,
                    project_id=target.project_id,
                    series_id=series_id,
                    chapter_key=chapter_key,
                    chapter_run_id=target.run_id,
                    adaptation_id=str(target.adaptation_id),
                    episode_id=str(target.episode_id),
                    episode_no=target.episode_no,
                    visual_version_id=str(target.visual_version_id),
                )
            lock = AutomationChapterLock(
                adaptation_id=target.adaptation_id,
                episode_id=target.episode_id,
                visual_version_id=target.visual_version_id,
                delivery_variant_id=variant_id,
            )
            locks = dict(state.snapshot.chapter_locks)
            locks[chapter_key] = lock
            snapshot_updates: dict[str, Any] = {"chapter_locks": locks}
            if chapter_key == state.snapshot.chapter_keys[0]:
                snapshot_updates.update(
                    {
                        "adaptation_id": target.adaptation_id,
                        "episode_id": target.episode_id,
                        "visual_version_id": target.visual_version_id,
                    }
                )
            refreshed_snapshot = state.snapshot.model_copy(update=snapshot_updates)
            refreshed_plan = list(state.plan)
            if variant_id:
                refreshed_plan = self._seed_and_bind_automatic_plan(
                    session,
                    task_id=task_id,
                    snapshot=refreshed_snapshot,
                    plan=refreshed_plan,
                )

        previous = {node.node_id: node for node in state.nodes}
        merged_plan = []
        for node in refreshed_plan:
            old = previous.get(node.node_id)
            if old is not None:
                node = node.model_copy(update={"status": old.status, "attempts": old.attempts})
            merged_plan.append(node)
        state.snapshot = refreshed_snapshot
        state.plan = tuple(merged_plan)
        state._nodes = {node.node_id: node for node in state.plan}
        state._refresh_chapter_cursor()
        self._persist_automatic_state(task_id, state)

    def _persist_automatic_state(self, task_id: str, state: Any, result_payload: dict[str, Any] | None = None) -> None:
        """Checkpoint the JSON automation contract across worker restarts."""
        from taletoon.db.models import WorkbenchTask
        from taletoon.db.row_lock import lock_row
        from taletoon.picturebook.fairy_tale_automation import dump_automation_task_snapshot

        with session_scope(self._database_url) as session:
            # Pause/resume requests write this task too: lock before reading.
            task = lock_row(session, WorkbenchTask, task_id=task_id)
            if task is None:
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
            input_payload = dict(task.input_payload or {})
            if hasattr(state, "snapshot"):
                input_payload["automation_snapshot"] = dump_automation_task_snapshot(state.snapshot)
                task.input_payload = input_payload
            task.result_payload = result_payload or _automatic_state_result(state)

    def pause_fairy_tale_automatic_production(self, task_id: str) -> dict:
        return self._control_fairy_tale_automatic_task(task_id, "pause")

    def resume_fairy_tale_automatic_production(self, task_id: str) -> dict:
        task = self._get_automatic_task_or_raise(task_id)
        if task.get("status") not in {"paused", "failed"}:
            raise AutomaticTaskConflictError("当前任务状态不支持继续")
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            clear_workbench_task_error(session, task_id)
            clear_workbench_task_cancel_request(session, task_id)
            update_workbench_task(session, task_id, status="queued", progress_message="等待继续执行")
            append_workbench_task_event(session, task_id, "info", task.stage, "已请求继续自动生产")
        self._start_fairy_tale_automatic_thread(task_id)
        return self.get_task(task_id) or {"task_id": task_id}

    def retry_fairy_tale_automatic_production(self, task_id: str, *, resume_target: str) -> dict:
        target = str(resume_target or "").strip()
        if not target:
            raise ValueError("resume_target 不能为空")
        task = self._get_automatic_task_or_raise(task_id)
        with session_scope(self._database_url) as session:
            persisted_task = _get_task(session, task_id)
            result = dict(persisted_task.result_payload or {}) if persisted_task is not None else {}
        targets = dict(result.get("automation_result") or {}).get("recovery_targets") or []
        if not any(str(item.get("node_id") or "") == target for item in targets if isinstance(item, dict)):
            raise AutomaticTaskConflictError("失败节点不属于任务返回的恢复目标")
        if task.get("status") not in {"paused", "failed"}:
            raise AutomaticTaskConflictError("当前任务状态不支持节点重试")
        with session_scope(self._database_url) as session:
            from taletoon.picturebook.production_repositories import reset_nodes_for_retry

            planned_nodes = dict(result.get("automation_result") or {}).get("planned_nodes") or []
            target_node = next(
                (item for item in planned_nodes if isinstance(item, dict) and item.get("node_id") == target),
                None,
            )
            reset_nodes_for_retry(
                session,
                parent_task_id=task_id,
                node_ids=[int(node_id) for node_id in (target_node or {}).get("production_node_ids") or []],
            )
            current = _get_task(session, task_id)
            clear_workbench_task_error(session, task_id)
            update_workbench_task(session, task_id, status="queued", progress_message=f"等待重试 {target}")
            append_workbench_task_event(
                session, task_id, "info", current.stage, "已请求重试失败节点", {"resume_target": target}
            )
        self._start_fairy_tale_automatic_thread(task_id, resume_target=target)
        return self.get_task(task_id) or {"task_id": task_id}

    def _control_fairy_tale_automatic_task(self, task_id: str, action: str) -> dict:
        task = self._get_automatic_task_or_raise(task_id)
        if action != "pause":
            raise ValueError("不支持的自动生产控制操作")
        if task.get("status") in {"succeeded", "cancelled"}:
            raise AutomaticTaskConflictError("当前任务已结束，不能暂停")
        if task.get("status") == "paused":
            return task
        if task.get("status") not in {"queued", "running"}:
            raise AutomaticTaskConflictError("当前任务状态不支持暂停")
        with session_scope(self._database_url) as session:
            current = _get_task(session, task_id)
            update_workbench_task(session, task_id, status="paused", progress_message="已请求暂停自动生产")
            append_workbench_task_event(session, task_id, "warning", current.stage, "已请求暂停自动生产")
        return self.get_task(task_id) or {"task_id": task_id}

    def _get_automatic_task_or_raise(self, task_id: str) -> dict:
        task = self.get_task(task_id)
        if task is None or task.get("task_type") != "fairy_tale_automatic_production":
            raise AutomaticTaskNotFoundError("自动生产任务不存在")
        return task

    def get_fairy_tale_automatic_production_details(self, task_id: str) -> dict:
        task = self._get_automatic_task_or_raise(task_id)
        payload = dict(task.get("input_summary") or {})
        with session_scope(self._database_url) as session:
            persisted = _get_task(session, task_id)
            result = dict(persisted.result_payload or {}) if persisted is not None else {}
        status = str(task.get("status") or "")
        automation = dict(task.get("automation") or {})
        targets = (
            dict(result.get("automation_result") or {}).get("recovery_targets")
            or automation.get("recovery_targets")
            or []
        )
        from taletoon.workbench.issue_catalog import explain_failure

        failure_text = str(task.get("error_message") or task.get("failure_message") or "")
        issue = (
            explain_failure(failure_text, task_type="picturebook_production_job").to_dict()
            if failure_text and (status == "failed" or status.startswith("paused"))
            else None
        )
        return task | {
            "issue": issue,
            "scope": payload.get("scope"),
            "story_version_id": payload.get("story_version_id"),
            "next_action": (
                "重试返回的失败节点"
                if targets
                else "等待后台任务执行"
                if status in {"queued", "running"}
                else "继续自动生产"
                if status == "paused"
                else "查看已生成产物"
                if status == "succeeded"
                else "检查失败原因后继续"
            ),
            "retries": result.get("retry_history") or [],
        }
