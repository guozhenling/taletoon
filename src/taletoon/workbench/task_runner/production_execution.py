"""Seeding the production graph, scheduling runnable nodes and recording node results."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon import usage
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    update_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
)
from taletoon.workbench.errors import (
    TaskCancelledError,
    TaskPausedError,
    _is_retryable_production_error,
    _provider_diagnostic,
)
from taletoon.workbench.task_store import (
    STAGE_ANALYZING,
    STAGE_COMPLETED,
    STAGE_VALIDATING,
    _get_task,
    _mark_running,
    _run_with_sqlite_lock_retry,
    _task_event_details,
)


class ProductionExecutionMixin:
    """Seeding the production graph, scheduling runnable nodes and recording node results."""

    def run_production_job(
        self,
        task_id: str,
        job_id: str,
        resume_retryable: bool = False,
        loop_claimed: bool = False,
    ) -> None:
        """Drive the job's steps until it finishes, stops, or pauses.

        Exactly one loop runs per job in this process. A request to continue
        while the loop is alive sets a wake-up instead of starting another loop;
        the loop then makes one more pass before it exits.
        """
        if not loop_claimed:
            with self._lock:
                if job_id in self._production_loops:
                    self._production_wakeups.add(job_id)
                    return
                self._production_loops.add(job_id)
        try:
            while True:
                self._run_production_loop(task_id, job_id, resume_retryable)
                with self._lock:
                    if job_id not in self._production_wakeups:
                        self._production_loops.discard(job_id)
                        return
                    self._production_wakeups.discard(job_id)
                resume_retryable = True
        except BaseException:
            with self._lock:
                self._production_loops.discard(job_id)
                self._production_wakeups.discard(job_id)
            raise

    def _run_production_loop(self, task_id: str, job_id: str, resume_retryable: bool) -> None:
        from taletoon.db.workbench_repositories import summarize_workbench_child_progress
        from taletoon.picturebook.production_repositories import list_runnable_nodes

        self._ensure_startup_recovery(task_id=job_id)
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            if task is not None and bool((task.input_payload or {}).get("autonomous")):
                self._seed_autonomous_production_nodes(session, task_id=task_id)
            elif task is not None and bool(
                (task.input_payload or {}).get("packaging_only") or (task.input_payload or {}).get("recompose_only")
            ):
                payload = dict(task.input_payload or {})
                self._seed_production_nodes(
                    session,
                    task_id=task_id,
                    project_id=str(payload["project_id"]),
                    variant_id=str(payload["delivery_variant_id"]),
                    episode_no=None,
                    production_stage=None,
                )
            resume_retryable = resume_retryable or bool(task is not None and task.status == "paused")
            _mark_running(session, task_id)

        while True:
            try:
                self._checkpoint_production_task(task_id, phase="loop")
            except TaskPausedError:
                return
            with session_scope(self._database_url) as session:
                task = _get_task(session, task_id)
                if task is not None and bool((task.input_payload or {}).get("autonomous")):
                    self._seed_autonomous_production_nodes(session, task_id=task_id)
                elif task is not None and bool(
                    (task.input_payload or {}).get("packaging_only") or (task.input_payload or {}).get("recompose_only")
                ):
                    payload = dict(task.input_payload or {})
                    self._seed_production_nodes(
                        session,
                        task_id=task_id,
                        project_id=str(payload["project_id"]),
                        variant_id=str(payload["delivery_variant_id"]),
                        episode_no=None,
                        production_stage=None,
                    )
                runnable = [
                    node
                    for node in list_runnable_nodes(
                        session,
                        job_id,
                        include_manually_remediated=resume_retryable,
                    )
                    if node.status == "pending" or resume_retryable
                ]
                child_progress = summarize_workbench_child_progress(session, task_id)
                all_succeeded = bool(child_progress) and (
                    child_progress["counts"]["total"] > 0
                    and child_progress["counts"]["succeeded"] == child_progress["counts"]["total"]
                )
                any_running = bool(child_progress) and child_progress["counts"]["running"] > 0
            if all_succeeded:
                self._record_production_job_terminal_state(task_id, succeeded=True)
                return
            if not runnable and not any_running:
                with self._lock:
                    woken = job_id in self._production_wakeups
                if woken:
                    return  # a continue arrived: run() makes another pass instead of failing the job
                self._record_production_job_terminal_state(task_id, succeeded=False)
                return
            if not runnable:
                # Steps of this job are running elsewhere (another process); wait instead of spinning.
                time.sleep(1.0)
                continue
            self.schedule_runnable_nodes(job_id, include_retryable=resume_retryable)

    def schedule_runnable_nodes(self, job_id: str, *, include_retryable: bool = False) -> None:
        from taletoon.picturebook.production_models import load_production_config_snapshot
        from taletoon.picturebook.production_repositories import get_delivery_variant, list_runnable_nodes

        with session_scope(self._database_url) as session:
            task = _get_task(session, job_id)
            if task is None:
                raise ValueError(f"production job {job_id} 不存在")
            variant_id = str(
                (task.input_payload or {}).get("delivery_variant_id")
                or (task.input_payload or {}).get("variant_id")
                or ""
            )
            if not variant_id:
                raise ValueError(f"production job {job_id} 缺少 delivery_variant_id")
            variant = get_delivery_variant(session, variant_id)
            if variant is None:
                raise ValueError(f"delivery variant {variant_id} 不存在")
            snapshot = load_production_config_snapshot(
                variant.language,
                variant.production_config_snapshot_json,
            )
            runnable = [
                {
                    "id": node.id,
                    "node_type": node.node_type,
                    "status": node.status,
                }
                for node in list_runnable_nodes(
                    session,
                    job_id,
                    include_manually_remediated=include_retryable,
                )
                if node.status == "pending" or include_retryable
            ]

        image_nodes: list[int] = []
        tts_nodes: list[int] = []
        serial_nodes: list[int] = []
        for node in runnable:
            if node["node_type"] == "comic_page_image":
                image_nodes.append(int(node["id"]))
            elif node["node_type"] == "tts_segment":
                tts_nodes.append(int(node["id"]))
            else:
                serial_nodes.append(int(node["id"]))

        # Page images and narration clips spend minutes waiting on providers
        # and milliseconds writing, so they run in pools even on SQLite: nodes
        # commit before calling a provider (no write lock held while waiting),
        # WAL lets readers through, busy_timeout absorbs short write overlaps,
        # and node outcomes are recorded with a locked-database retry.
        from taletoon.config import Settings

        settings = Settings()  # read fresh, so a .env change applies to the next batch
        image_workers = max(1, int(settings.image_concurrency or snapshot.concurrency.image))
        tts_workers = max(1, int(settings.tts_concurrency or snapshot.concurrency.tts))
        if image_workers == 1 and tts_workers == 1:
            for node_id in [*serial_nodes, *image_nodes, *tts_nodes]:
                try:
                    self._checkpoint_production_task(job_id, phase="before_schedule")
                except TaskPausedError:
                    return
                self._execute_production_node(job_id, node_id)
            return

        futures = []
        with (
            ThreadPoolExecutor(
                max_workers=image_workers,
                thread_name_prefix=f"production-image-{job_id[:8]}",
            ) as image_pool,
            ThreadPoolExecutor(
                max_workers=tts_workers,
                thread_name_prefix=f"production-tts-{job_id[:8]}",
            ) as tts_pool,
        ):
            for node_id in image_nodes:
                self._checkpoint_production_task(job_id, phase="before_schedule")
                futures.append(image_pool.submit(self._execute_production_node, job_id, node_id))
            for node_id in tts_nodes:
                self._checkpoint_production_task(job_id, phase="before_schedule")
                futures.append(tts_pool.submit(self._execute_production_node, job_id, node_id))
            for node_id in serial_nodes:
                self._checkpoint_production_task(job_id, phase="before_schedule")
                self._execute_production_node(job_id, node_id)
            for future in futures:
                future.result()

    def _picturebook_generation_mode(self, project_id: str) -> str:
        from taletoon.picturebook.story_tasks import get_picturebook_generation_mode

        with session_scope(self._database_url) as session:
            return get_picturebook_generation_mode(session, project_id)

    def _run_picturebook_production_job(
        self,
        task_id: str,
        *,
        project_id: str,
        variant_id: str,
        episode_no: int | None,
        production_stage: str | None,
    ) -> None:
        generation_mode = self._picturebook_generation_mode(project_id)
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            task_payload = dict(task.input_payload or {}) if task is not None else {}
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                    extra={
                        "delivery_variant_id": variant_id,
                        "episode_no": episode_no,
                        "production_scope": "full_story" if episode_no is None else "episode",
                        "production_stage": production_stage,
                        "chapter_key": task_payload.get("chapter_key"),
                        "chapter_run_id": task_payload.get("chapter_run_id"),
                    },
                ),
            )
            _mark_running(session, task_id)
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="generating",
            )
            seeded = self._seed_production_nodes(
                session,
                task_id=task_id,
                project_id=project_id,
                variant_id=variant_id,
                episode_no=episode_no,
                production_stage=production_stage,
            )
            progress(
                STAGE_VALIDATING,
                "info",
                f"已加载 {seeded} 个生产节点，准备按依赖关系调度执行",
                {"current": 0, "total": seeded},
            )
        self.run_production_job(task_id, task_id)

    def _seed_production_nodes(
        self,
        session: Session,
        *,
        task_id: str,
        project_id: str,
        variant_id: str,
        episode_no: int | None,
        production_stage: str | None,
    ) -> int:
        from taletoon.picturebook.production_graph import (
            build_episode_graph,
            build_fairy_tale_packaging_graph,
            build_fairy_tale_page_turn_recompose_graph,
            build_full_story_graph,
            build_series_chapter_graph,
        )
        from taletoon.picturebook.production_repositories import create_or_get_node

        task = _get_task(session, task_id)
        payload = dict(task.input_payload or {}) if task is not None else {}
        if payload.get("recompose_only"):
            variants = dict(payload.get("delivery_variant_ids") or {})
            nodes = build_fairy_tale_page_turn_recompose_graph(
                session,
                project_id=project_id,
                english_variant_id=str(variants.get("en") or variant_id),
                chinese_variant_id=str(variants.get("zh") or ""),
            )
        elif payload.get("packaging_only"):
            variants = dict(payload.get("delivery_variant_ids") or {})
            nodes = build_fairy_tale_packaging_graph(
                session,
                project_id=project_id,
                english_variant_id=str(variants.get("en") or variant_id),
                chinese_variant_id=str(variants.get("zh") or ""),
                bilingual_english_variant_id=str(variants.get("en_bilingual") or "") or None,
            )
        elif payload.get("series_chapter"):
            nodes = build_series_chapter_graph(
                session,
                series_id=str(payload.get("series_id") or ""),
                chapter_key=str(payload.get("chapter_key") or ""),
                variant_id=variant_id,
            )
        elif episode_no is None:
            nodes = build_full_story_graph(session, project_id, variant_id)
        else:
            nodes = build_episode_graph(session, project_id, variant_id, episode_no)
        if production_stage is not None:
            allowed_types = {
                "tts": {"story_plan", "localization_script", "tts_segment"},
                "compose": {"subtitle_timeline", "video_compose", "quality_check"},
            }[production_stage]
            selected_keys = {node.node_key for node in nodes if node.node_type in allowed_types}
            nodes = [
                node.model_copy(
                    update={
                        "depends_on": tuple(dependency for dependency in node.depends_on if dependency in selected_keys)
                    }
                )
                for node in nodes
                if node.node_type in allowed_types
            ]
        for node in nodes:
            delivery_variant_id = node.idempotency_key.split("|", 3)[2]
            create_or_get_node(session, task_id, node, delivery_variant_id=delivery_variant_id)
        session.commit()
        return len(nodes)

    def _seed_autonomous_production_nodes(self, session: Session, *, task_id: str) -> int:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation, list_episodes
        from taletoon.picturebook.production_graph import (
            build_autonomous_preparation_graph,
            build_bilingual_autonomous_graph,
        )
        from taletoon.picturebook.production_repositories import (
            create_or_get_node,
            ensure_chinese_localized_segments,
        )

        task = _get_task(session, task_id)
        if task is None:
            raise ValueError("生产任务不存在")
        payload = dict(task.input_payload or {})
        variants = dict(payload.get("delivery_variant_ids") or {})
        english_variant_id = str(variants.get("en") or "")
        chinese_variant_id = str(variants.get("zh") or "")
        if not english_variant_id or not chinese_variant_id:
            raise ValueError("双语自动生产任务缺少交付版本")
        project_id = str(payload.get("project_id") or "")
        settings_hash = str(payload.get("settings_snapshot_hash") or "")
        latest_adaptation = get_latest_adaptation(session, project_id)
        has_episodes = bool(latest_adaptation is not None and list_episodes(session, latest_adaptation.adaptation_id))
        if latest_adaptation is None or latest_adaptation.status != "confirmed" or not has_episodes:
            # A previous provider timeout could have left preparation nodes marked
            # succeeded while persisting a confirmed adaptation with no episodes.
            # Re-open both preparation nodes so recovery can rebuild the plan.
            session.query(PicturebookProductionNode).filter(
                PicturebookProductionNode.parent_task_id == task_id,
                PicturebookProductionNode.delivery_variant_id == english_variant_id,
                PicturebookProductionNode.node_type.in_(("story_plan", "script_review", "character_design")),
            ).update(
                {
                    "status": "pending",
                    "retryable": False,
                    "blocked_reason": None,
                    "attempt_no": 0,
                    "progress_current": 0,
                    "artifact_ids_json": [],
                },
                synchronize_session=False,
            )
        preparation = build_autonomous_preparation_graph(
            project_id=project_id,
            delivery_variant_id=english_variant_id,
            settings_hash=settings_hash,
        )
        for node in preparation:
            create_or_get_node(
                session,
                task_id,
                node,
                delivery_variant_id=english_variant_id,
            )
        preparation_statuses = {
            node.node_key: node.status
            for node in session.query(PicturebookProductionNode)
            .filter_by(parent_task_id=task_id, delivery_variant_id=english_variant_id)
            .filter(PicturebookProductionNode.node_type.in_(("story_plan", "script_review", "character_design")))
            .all()
        }
        if any(preparation_statuses.get(node.node_key) != "succeeded" for node in preparation):
            session.commit()
            return len(preparation)

        ensure_chinese_localized_segments(
            session,
            english_variant_id=english_variant_id,
            chinese_variant_id=chinese_variant_id,
        )
        nodes = build_bilingual_autonomous_graph(
            session,
            project_id=project_id,
            english_variant_id=english_variant_id,
            chinese_variant_id=chinese_variant_id,
        )
        dependency_replacements = {node.node_key.split(":", 1)[0]: node.node_key for node in preparation}
        media_nodes = []
        for node in nodes:
            if node.node_type in {"story_plan", "script_review", "character_design"}:
                continue
            media_nodes.append(
                node.model_copy(
                    update={
                        "depends_on": tuple(
                            dependency_replacements.get(dependency.split(":", 1)[0], dependency)
                            for dependency in node.depends_on
                        )
                    }
                )
            )
        for node in media_nodes:
            variant_id = node.idempotency_key.split("|", 3)[2]
            create_or_get_node(
                session,
                task_id,
                node,
                delivery_variant_id=variant_id,
            )
        session.commit()
        return len(preparation) + len(media_nodes)

    def _execute_production_node(self, job_id: str, node_id: int, *, raise_on_failure: bool = False) -> None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_running

        self._checkpoint_production_task(job_id, phase="before_node_start")
        if not self._claim_production_node(node_id):
            return  # already running or finished: someone else has it
        with session_scope(self._database_url) as session:
            task = _get_task(session, job_id)
            node = session.get(PicturebookProductionNode, node_id)
            if task is None or node is None:
                raise ValueError(f"production node {node_id} for job {job_id} 不存在")
            execution_attempt = int(node.attempt_no) + 1
            update_workbench_task(
                session,
                job_id,
                status="running",
                stage=node.node_type,
                progress_message=f"正在执行 {node.node_key}",
                started_at=task.started_at or datetime.now(UTC),
                bump_updated_at=True,
            )
            mark_node_running(session, node, execution_attempt=execution_attempt)
            append_workbench_task_event(
                session,
                job_id,
                level="info",
                stage=node.node_type,
                message=f"开始执行 {node.node_key}",
                details=_task_event_details(
                    session,
                    job_id,
                    {
                        "node_key": node.node_key,
                        "node_type": node.node_type,
                        "current": 0,
                        "total": node.progress_total,
                        "attempt": execution_attempt,
                        "retryable": False,
                    },
                ),
            )
            task_payload = dict(task.input_payload or {})
            context = {
                "task_id": job_id,
                "job_id": job_id,
                "project_id": str(task_payload.get("project_id") or ""),
                "delivery_variant_id": node.delivery_variant_id,
                "adaptation_id": str(task_payload.get("adaptation_id") or ""),
                "visual_version_id": str(task_payload.get("visual_version_id") or ""),
                "chapter_run_id": str(task_payload.get("chapter_run_id") or ""),
                "chapter_key": str(task_payload.get("chapter_key") or ""),
                "episode_no": task_payload.get("episode_no"),
                "node_id": node.id,
                "node_key": node.node_key,
                "node_type": node.node_type,
                "depends_on": tuple(node.depends_on_json or []),
                "attempt": execution_attempt,
                "target_page_numbers": tuple(task_payload.get("target_page_numbers") or ()),
            }
            session.commit()

        handler = self._production_node_handlers.get(context["node_type"])
        if handler is None:
            raise RuntimeError(f"P4.3 adapter missing for node type {context['node_type']}")

        try:
            self._checkpoint_production_task(job_id, phase="before_external_call")
            with usage.collecting() as used:
                try:
                    result = handler(**context)
                finally:
                    # paid calls count whether the step then succeeds or not
                    usage.flush(self._database_url, job_id, str(context["node_key"]), used)
        except TaskPausedError as exc:
            self._record_production_node_paused(
                job_id,
                node_id,
                execution_attempt=execution_attempt,
                reason=str(exc) or "父任务已暂停",
            )
            if raise_on_failure:
                raise
            return
        except TaskCancelledError as exc:
            self._record_production_node_failure(
                job_id,
                node_id,
                exc,
                execution_attempt=execution_attempt,
            )
            raise
        except Exception as exc:  # noqa: BLE001 - classify and persist node failure
            self._record_production_node_failure(
                job_id,
                node_id,
                exc,
                execution_attempt=execution_attempt,
            )
            if raise_on_failure:
                # The automatic state machine owns retry/pause transitions; the
                # legacy production executor must not block its next attempt.
                with session_scope(self._database_url) as session:
                    update_workbench_task(
                        session,
                        job_id,
                        status="running",
                        error_code=None,
                        error_message=None,
                    )
                raise
            return

        self._record_production_node_success(
            job_id,
            node_id,
            result,
            execution_attempt=execution_attempt,
        )

    def _claim_production_node(self, node_id: int) -> bool:
        """Atomically take a step that is waiting to run.

        The conditional UPDATE marks it running only if nobody has (SQLite holds
        the write lock until commit; Postgres locks the row and re-checks the
        condition), so a step dispatched twice still runs once.
        """
        from sqlalchemy import update

        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_models import ProductionNodeStatus

        claimable = [
            ProductionNodeStatus.pending.value,
            ProductionNodeStatus.retryable_failed.value,
            ProductionNodeStatus.blocked.value,
        ]

        def _claim() -> bool:
            with session_scope(self._database_url) as session:
                result = session.execute(
                    update(PicturebookProductionNode)
                    .where(PicturebookProductionNode.id == node_id)
                    .where(PicturebookProductionNode.status.in_(claimable))
                    .values(status=ProductionNodeStatus.running.value)
                    .execution_options(synchronize_session=False)
                )
                return result.rowcount == 1

        return bool(_run_with_sqlite_lock_retry(self._database_url, _claim))

    def _record_production_node_paused(
        self,
        job_id: str,
        node_id: int,
        *,
        execution_attempt: int,
        reason: str,
    ) -> None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_paused

        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, node_id)
            if node is None or node.status != "running":
                return
            mark_node_paused(
                session,
                node,
                blocked_reason=f"父任务暂停前未调用外部服务：{reason}",
            )
            append_workbench_task_event(
                session,
                job_id,
                level="warning",
                stage=node.node_type,
                message=f"{node.node_key} 因父任务暂停而等待恢复",
                details=_task_event_details(
                    session,
                    job_id,
                    {
                        "node_key": node.node_key,
                        "node_type": node.node_type,
                        "current": node.progress_current,
                        "total": node.progress_total,
                        "attempt": execution_attempt,
                        "retryable": True,
                    },
                ),
            )

    def _record_production_node_success(
        self,
        job_id: str,
        node_id: int,
        result: Any,
        *,
        execution_attempt: int,
    ) -> None:

        payload = result if isinstance(result, dict) else {}
        artifact_ids = list(payload.get("artifact_ids") or [])
        _run_with_sqlite_lock_retry(
            self._database_url,
            lambda: self._persist_production_node_success(job_id, node_id, artifact_ids, execution_attempt),
        )

    def _persist_production_node_success(
        self, job_id: str, node_id: int, artifact_ids: list[str], execution_attempt: int
    ) -> None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_succeeded

        with session_scope(self._database_url) as session:
            task = _get_task(session, job_id)
            node = session.get(PicturebookProductionNode, node_id)
            if task is None or node is None:
                raise ValueError(f"production node {node_id} 不存在")
            mark_node_succeeded(
                session,
                node,
                artifact_ids=artifact_ids,
                execution_attempt=execution_attempt,
            )
            if task.status != "paused":
                update_workbench_task(
                    session,
                    job_id,
                    status="running",
                    stage=node.node_type,
                    progress_message=f"已完成 {node.node_key}",
                    bump_updated_at=True,
                )
            append_workbench_task_event(
                session,
                job_id,
                level="info",
                stage=node.node_type,
                message=f"已完成 {node.node_key}",
                details=_task_event_details(
                    session,
                    job_id,
                    {
                        "node_key": node.node_key,
                        "node_type": node.node_type,
                        "current": node.progress_total,
                        "total": node.progress_total,
                        "attempt": execution_attempt,
                        "retryable": False,
                    },
                ),
            )

    def _record_production_node_failure(
        self,
        job_id: str,
        node_id: int,
        exc: Exception,
        *,
        execution_attempt: int,
    ) -> None:
        _run_with_sqlite_lock_retry(
            self._database_url,
            lambda: self._persist_production_node_failure(
                job_id,
                node_id,
                exc,
                execution_attempt=execution_attempt,
            ),
        )

    def _persist_production_node_failure(
        self,
        job_id: str,
        node_id: int,
        exc: Exception,
        *,
        execution_attempt: int,
    ) -> None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_failed, mark_node_retryable

        message = str(exc) or exc.__class__.__name__
        retryable = _is_retryable_production_error(exc)
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, node_id)
            if node is None:
                raise ValueError(f"production node {node_id} 不存在")
            if retryable and execution_attempt < node.max_attempts:
                mark_node_retryable(
                    session,
                    node,
                    blocked_reason=message,
                    execution_attempt=execution_attempt,
                )
            else:
                retryable = False
                mark_node_failed(
                    session,
                    node,
                    blocked_reason=message,
                    execution_attempt=execution_attempt,
                )
            failure_payload = {
                "job_id": job_id,
                "failure_node_ids": [node.node_key],
                "retryable_node_ids": [node.node_key] if retryable else [],
                "remediation": (
                    "请恢复任务以重试可恢复节点。" if retryable else "请修复配置、输入或依赖资产后恢复任务。"
                ),
                "failure": {
                    "node_key": node.node_key,
                    "node_type": node.node_type,
                    "attempt": execution_attempt,
                    "max_attempts": node.max_attempts,
                    "retryable": retryable,
                    "category": "retryable_provider" if retryable else "deterministic_input",
                    "message": message,
                    **_provider_diagnostic(exc),
                },
            }
            self._record_production_node_manifest_failure(
                session,
                node=node,
                message=message,
                execution_attempt=execution_attempt,
                retryable=retryable,
            )
            self._block_dependent_nodes(
                session,
                job_id=job_id,
                failed_node_key=node.node_key,
                reason=message,
                retryable=retryable,
            )
            update_workbench_task(
                session,
                job_id,
                status="paused",
                stage=node.node_type,
                progress_message=f"{node.node_key} 执行失败，已暂停等待恢复：{message}",
                error_code="production_job_paused",
                error_message=f"{node.node_key} 执行失败，已暂停等待恢复：{message}",
                error_payload=failure_payload,
                bump_updated_at=True,
            )
            self._update_series_chapter_run_status(
                session,
                job_id,
                status="failed_action_required",
            )
            append_workbench_task_event(
                session,
                job_id,
                level="error",
                stage=node.node_type,
                message=f"{node.node_key} 执行失败：{message}",
                details=_task_event_details(
                    session,
                    job_id,
                    {
                        "node_key": node.node_key,
                        "node_type": node.node_type,
                        "current": node.progress_current,
                        "total": node.progress_total,
                        "attempt": execution_attempt,
                        "retryable": retryable,
                        "category": "retryable_provider" if retryable else "deterministic_input",
                    },
                ),
            )

    def _record_production_node_manifest_failure(
        self,
        session: Session,
        *,
        node: Any,
        message: str,
        execution_attempt: int,
        retryable: bool,
    ) -> None:
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report

        episode_id = self._episode_id_from_node_context(str(node.node_type), str(node.node_key))
        if episode_id is None:
            return
        try:
            episode_no = self._require_episode_no(session, episode_id)
        except ValueError:
            # Minimal recovery fixtures and legacy jobs may not have episode
            # rows. Node failure state must remain durable even if reporting
            # metadata is unavailable.
            return
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=str(node.delivery_variant_id),
            episode_no=episode_no,
            node_type=str(node.node_type),
            node_key=str(node.node_key),
            status="retryable_failed" if retryable else "blocked",
            artifact_ids=None,
            reused_asset_ids=None,
            output_paths=None,
            errors=[
                {
                    "message": message,
                    "attempt": execution_attempt,
                    "retryable": retryable,
                }
            ],
        )

    def _block_dependent_nodes(
        self,
        session: Session,
        *,
        job_id: str,
        failed_node_key: str,
        reason: str,
        retryable: bool,
    ) -> None:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_dependency_blocked

        nodes = (
            session.execute(
                select(PicturebookProductionNode)
                .where(PicturebookProductionNode.parent_task_id == job_id)
                .order_by(PicturebookProductionNode.id.asc())
            )
            .scalars()
            .all()
        )
        pending = {node.node_key: node for node in nodes if node.status == "pending"}
        frontier = [failed_node_key]
        seen = {failed_node_key}
        while frontier:
            dependency = frontier.pop(0)
            for node in pending.values():
                if node.node_key in seen:
                    continue
                if dependency not in (node.depends_on_json or []):
                    continue
                mark_node_dependency_blocked(
                    session,
                    node,
                    blocked_reason=f"依赖节点 {dependency} 未成功：{reason}",
                    retryable=retryable,
                )
                append_workbench_task_event(
                    session,
                    job_id,
                    level="warning",
                    stage=node.node_type,
                    message=f"{node.node_key} 已因依赖失败而阻塞",
                    details=_task_event_details(
                        session,
                        job_id,
                        {
                            "node_key": node.node_key,
                            "node_type": node.node_type,
                            "current": node.progress_current,
                            "total": node.progress_total,
                            "attempt": node.attempt_no,
                            "retryable": retryable,
                        },
                    ),
                )
                seen.add(node.node_key)
                frontier.append(node.node_key)
        session.flush()

    def _record_production_job_terminal_state(self, task_id: str, *, succeeded: bool) -> None:
        from taletoon.db.workbench_repositories import summarize_workbench_child_progress
        from taletoon.picturebook.fairy_tale_reporting import reconcile_delivery_variant_status

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            input_payload = dict(task.input_payload or {}) if task is not None else {}
            raw_variant_ids = (
                input_payload.get("delivery_variant_ids")
                or input_payload.get("delivery_variant_id")
                or input_payload.get("variant_id")
            )
            if isinstance(raw_variant_ids, dict):
                variant_ids = [str(value) for value in raw_variant_ids.values() if value]
            else:
                variant_ids = [str(raw_variant_ids)] if raw_variant_ids else []
            for variant_id in dict.fromkeys(variant_ids):
                reconcile_delivery_variant_status(session, variant_id)
            progress = summarize_workbench_child_progress(session, task_id) or {
                "counts": {"total": 0, "succeeded": 0},
                "failure_node_ids": [],
                "retryable_node_ids": [],
            }
            result = {
                "job_id": task_id,
                "counts": progress["counts"],
                "failure_node_ids": list(progress.get("failure_node_ids") or []),
                "retryable_node_ids": list(progress.get("retryable_node_ids") or []),
            }
            if succeeded:
                self._update_series_chapter_run_status(
                    session,
                    task_id,
                    status="completed",
                )
                update_workbench_task(
                    session,
                    task_id,
                    status="succeeded",
                    stage=STAGE_COMPLETED,
                    progress_message="童话漫画自动生产已完成",
                    result_payload=result,
                    finished_at=datetime.now(UTC),
                )
                append_workbench_task_event(
                    session,
                    task_id,
                    level="success",
                    stage=STAGE_COMPLETED,
                    message="童话漫画自动生产已完成",
                    details=_task_event_details(session, task_id, result),
                )
                return

            failure_node_ids = list(result.get("failure_node_ids") or [])
            remediation = (
                "请恢复任务以重试可恢复节点。"
                if result["retryable_node_ids"]
                else "请修复失败节点对应的配置、输入或依赖资产后恢复任务。"
            )
            message = (
                "童话漫画自动生产已暂停，请处理失败节点后恢复任务。"
                if result["failure_node_ids"]
                else "童话漫画自动生产已暂停，等待恢复。"
            )
            result["remediation"] = remediation
            should_pause = bool(task is not None and task.status == "paused") or bool(failure_node_ids)
            target_status = "paused" if should_pause else "failed"
            target_error_code = "production_job_paused" if should_pause else "production_job_failed"
            target_event_level = "warning" if should_pause else "error"
            if not should_pause:
                message = "童话漫画自动生产未完成，请处理失败节点后重试。"
                result["remediation"] = "请处理失败节点后重新提交或恢复任务。"
            self._update_series_chapter_run_status(
                session,
                task_id,
                status="failed_action_required" if should_pause else "not_started",
            )
            update_workbench_task(
                session,
                task_id,
                status=target_status,
                stage=STAGE_ANALYZING,
                progress_message=message,
                error_code=target_error_code,
                error_message=message,
                error_payload=result,
            )
            append_workbench_task_event(
                session,
                task_id,
                level=target_event_level,
                stage=STAGE_ANALYZING,
                message=message,
                details=_task_event_details(session, task_id, result),
            )
