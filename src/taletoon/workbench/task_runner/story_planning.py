"""Story-library review, episode planning and series chapter setup tasks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from taletoon.db.models import PicturebookProject, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    update_workbench_task,
)
from taletoon.picturebook.fairy_tale_prompts import ADAPTATION_PROMPT_VERSION
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
)
from taletoon.workbench.task_store import (
    STAGE_ANALYZING,
    STAGE_COMPLETED,
    STAGE_WRITING_REPORT,
    _mark_running,
    _serialize_with_events,
    _task_event_details,
)


class StoryPlanningMixin:
    """Story-library review, episode planning and series chapter setup tasks."""

    def submit_story_library_review(self, *, story_id: str) -> dict:
        """Queue a text-only story review; media providers are never involved."""
        return self._submit(
            task_type="story_library_review",
            input_payload={"story_id": story_id},
            input_summary={"story_id": story_id},
            worker=self._run_story_library_review,
            worker_kwargs={"story_id": story_id},
            kickoff_message="任务已创建，等待执行故事校验",
        )

    def submit_fairy_tale_episode_plan(self, *, project_id: str, pacing_preference: str | None = None) -> dict:
        """Queue fairy-tale episode/storyboard planning as observable work."""
        with session_scope(self._database_url) as session:
            from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            latest = get_latest_adaptation(session, project_id)
            if latest is None:
                raise ValueError("请先生成故事草稿")
            pacing = pacing_preference or latest.pacing_preference or "auto"
        return self._submit(
            task_type="fairy_tale_episode_plan",
            input_payload={"project_id": project_id, "pacing_preference": pacing},
            input_summary={"project_id": project_id, "pacing_preference": pacing},
            worker=self._run_fairy_tale_episode_plan,
            worker_kwargs={"project_id": project_id, "pacing_preference": pacing},
            kickoff_message="任务已创建，等待生成分集与分镜计划",
            kickoff_details={"project_id": project_id, "pacing_preference": pacing},
        )

    def submit_series_chapter_setup(
        self,
        *,
        series_id: str,
        chapter_key: str,
    ) -> dict:
        """Queue chapter-scoped draft planning without entering media production."""
        from taletoon.picturebook.series_production import get_chapter_continue_target
        from taletoon.story_library.source_resolver import resolve_story_library_source, source_fingerprint

        with session_scope(self._database_url) as session:
            target = get_chapter_continue_target(
                session,
                series_id=series_id,
                chapter_key=chapter_key,
            )
            if target.stage not in {"project_setup", "planning"}:
                raise ValueError("系列章节已通过规划门禁，请继续现有章节流程")
            source = resolve_story_library_source(session, chapter_key)
            if source is None:
                raise ValueError(f"未知系列章节来源 {chapter_key}")
            fingerprint = source_fingerprint(source)
            for existing in (
                session.query(WorkbenchTask)
                .filter_by(task_type="series_project_setup")
                .order_by(WorkbenchTask.submitted_at.desc())
            ):
                payload = dict(existing.input_payload or {})
                if payload.get("series_id") != series_id or payload.get("chapter_key") != chapter_key:
                    continue
                if (
                    existing.status in {"queued", "running", "succeeded"}
                    and payload.get("source_fingerprint") == fingerprint
                ):
                    return _serialize_with_events(session, existing)
            input_payload = {
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
                "project_id": target.project_id,
                "generation_mode": "fairy_tale_comic_v2",
                "setup_only": True,
                "source_fingerprint": fingerprint,
            }
        return self._submit(
            task_type="series_project_setup",
            input_payload=input_payload,
            input_summary={
                "series_id": series_id,
                "chapter_key": chapter_key,
                "project_id": input_payload["project_id"],
            },
            worker=self._run_series_chapter_setup,
            worker_kwargs={"series_id": series_id, "chapter_key": chapter_key},
            kickoff_message=f"任务已创建，等待准备系列章节 {chapter_key} 的故事规划",
            kickoff_details=build_picturebook_event_details(
                project_id=input_payload["project_id"],
                generation_mode="fairy_tale_comic_v2",
                extra={
                    "series_id": series_id,
                    "chapter_key": chapter_key,
                    "chapter_run_id": target.run_id,
                    "setup_only": True,
                    "next_action": "完成后刷新本章并继续审核故事规划。",
                },
            ),
        )

    def _run_story_library_review(self, task_id: str, *, story_id: str) -> None:
        from functools import partial

        from taletoon.config import Settings
        from taletoon.llm.client import chat_json
        from taletoon.story_library.service import run_review

        review_options = {"max_tokens": 8000, "temperature": 0.1, "json_mode": True}
        review_chat = partial(chat_json, **review_options)
        snapshot = {"model": Settings().llm_model, **review_options}

        with session_scope(self._database_url) as session:
            progress = self._make_progress(session, task_id)
            _mark_running(session, task_id)
            progress(STAGE_ANALYZING, "info", "读取故事原文与版本信息")
            progress(STAGE_ANALYZING, "info", "调用文本模型进行故事校验（长原文分段阅读）")
            result = run_review(session, story_id, review_chat, model_snapshot=snapshot)
            progress(STAGE_ANALYZING, "info", "校验结构化结果并保存审核档案")
        self._record_story_library_review_success(task_id, result)

    def _run_fairy_tale_episode_plan(self, task_id: str, *, project_id: str, pacing_preference: str) -> None:
        """Generate episodes and hydrated storyboards without blocking an API request."""
        from taletoon.api.fairy_tale_routes import _restore_source_context, _runtime_chat_json
        from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
        from taletoon.picturebook.fairy_tale_repositories import (
            create_story_adaptation,
            get_latest_adaptation,
            serialize_adaptation,
        )
        from taletoon.picturebook.fairy_tale_review_service import review_plan, review_plan_contract
        from taletoon.picturebook.fairy_tale_service import (
            FairyTalePlanningError,
            build_episode_plan,
            compute_plan_hash,
            estimate_costs,
        )

        with session_scope(self._database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            latest = get_latest_adaptation(session, project_id)
            if latest is None:
                raise ValueError("请先生成故事草稿")
            source_id = dict(project.story_brief or {}).get("source_id", "")
            draft = _restore_source_context(
                session,
                serialize_adaptation(latest, session=session),
                source_id,
                latest.source_version_id,
            )
            progress = self._make_progress(session, task_id, base_details={"project_id": project_id})
            _mark_running(session, task_id)
            progress(
                STAGE_ANALYZING, "info", "第 1/3 步：调用模型生成分集边界", {"story_map_count": len(draft.story_map)}
            )
            try:
                plan = build_episode_plan(
                    draft,
                    pacing_preference=pacing_preference,
                    chat_json_fn=_runtime_chat_json,
                    allow_preview_fallback=False,
                )
            except FairyTalePlanningError:
                raise
            if plan.error is not None:
                progress(
                    STAGE_ANALYZING,
                    "error",
                    f"分镜规划需要修订: {plan.error.code}",
                    {"code": plan.error.code, "status": plan.status, "remediation": plan.error.remediation},
                )
                raise FairyTalePlanningError(
                    f"{plan.error.code}: {plan.error.message}",
                    code=plan.error.code,
                    remediation=plan.error.remediation,
                    status=plan.status,
                )
            progress(
                STAGE_ANALYZING,
                "info",
                f"第 2/3 步：逐集生成分镜（共 {len(plan.episodes)} 集）",
                {"episode_count": len(plan.episodes)},
            )
            quality = evaluate_adaptation_quality(plan)
            independent_review = review_plan(plan)
            contract_review = review_plan_contract(plan)
            progress(STAGE_WRITING_REPORT, "info", "第 3/3 步：校验并保存分集与分镜计划")
            plan = plan.model_copy(
                update={
                    "quality_result": quality,
                    "independent_review": contract_review,
                    "review_result": independent_review.model_dump(),
                    "planning_prompt_versions": {
                        "adaptation": ADAPTATION_PROMPT_VERSION,
                        "episode": "fairy_tale_v3_episode_v1",
                        "storyboard": "fairy_tale_v3_storyboard_v1",
                        "review": independent_review.reviewer_version,
                    },
                    "source_beat_coverage": quality["source_beat_coverage"],
                }
            )
            plan_hash = compute_plan_hash(plan)
            record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=plan_hash)
            session.commit()
            summary = {
                "project_id": project_id,
                "adaptation_id": record.adaptation_id,
                "plan_hash": plan_hash,
                "episode_count": len(plan.episodes),
                "frame_count": sum(len(ep.frames) for ep in plan.episodes),
                "cost_estimate": estimate_costs(plan),
            }
        self._record_episode_plan_success(task_id, summary)

    def _run_series_chapter_setup(
        self,
        task_id: str,
        *,
        series_id: str,
        chapter_key: str,
    ) -> None:
        """Create only a draft chapter plan; confirmation and media remain gated."""
        from taletoon.api.fairy_tale_routes import _runtime_chat_json
        from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
        from taletoon.picturebook.fairy_tale_repositories import create_story_adaptation
        from taletoon.picturebook.fairy_tale_service import (
            FairyTalePlanningError,
            build_adaptation_draft,
            build_episode_plan,
            compute_plan_hash,
        )
        from taletoon.story_library.source_resolver import resolve_story_library_source

        with session_scope(self._database_url) as session:
            from taletoon.picturebook.series_production import get_chapter_continue_target

            target = get_chapter_continue_target(
                session,
                series_id=series_id,
                chapter_key=chapter_key,
            )
            progress = self._make_progress(
                session,
                task_id,
                base_details={
                    "project_id": target.project_id,
                    "series_id": series_id,
                    "chapter_key": chapter_key,
                    "chapter_run_id": target.run_id,
                    "setup_only": True,
                },
            )
            _mark_running(session, task_id)
            progress(STAGE_ANALYZING, "info", "读取已审核章节来源并准备故事草稿")
            source = resolve_story_library_source(session, chapter_key)
            if source is None:
                raise ValueError(f"未知系列章节来源 {chapter_key}")
            draft = build_adaptation_draft(
                source_id=chapter_key,
                age_range="13-17",
                pacing_preference="auto",
                narration_language="en",
                chat_json_fn=_runtime_chat_json,
                allow_preview_fallback=False,
                source_override=source,
            )
            progress(STAGE_ANALYZING, "info", "准备本章分集边界与分镜草稿")

            def record_storyboard_telemetry(item: dict[str, Any]) -> None:
                if item.get("request_kind") != "storyboard_batch":
                    return
                batch_no = item.get("batch_no")
                attempt = item.get("attempt")
                raw_count = item.get("raw_frame_count")
                filtered_count = item.get("filtered_frame_count")
                progress(
                    STAGE_ANALYZING,
                    "info" if item.get("outcome") == "succeeded" else "warning",
                    f"第 {batch_no} 批分镜响应：第 {attempt} 次，原始 {raw_count if raw_count is not None else 0} 个，"
                    f"当前批次有效 {filtered_count if filtered_count is not None else 0} 个",
                    {
                        "request_kind": "storyboard_batch",
                        "batch_no": batch_no,
                        "attempt": attempt,
                        "raw_frame_count": raw_count,
                        "filtered_frame_count": filtered_count,
                        "returned_story_beat_ids": item.get("returned_story_beat_ids", []),
                        "outcome": item.get("outcome"),
                    },
                )

            plan = build_episode_plan(
                draft,
                pacing_preference="auto",
                chat_json_fn=_runtime_chat_json,
                allow_preview_fallback=False,
                telemetry_callback=record_storyboard_telemetry,
            )
            if plan.error is not None:
                raise FairyTalePlanningError(
                    f"{plan.error.code}: {plan.error.message}",
                    code=plan.error.code,
                    remediation=plan.error.remediation,
                    status=plan.status,
                )
            plan = plan.model_copy(update={"quality_result": evaluate_adaptation_quality(plan)})
            record = create_story_adaptation(
                session,
                project_id=target.project_id,
                draft=plan,
                plan_hash=compute_plan_hash(plan),
                confirmed=False,
            )
            session.commit()
            summary = {
                "project_id": target.project_id,
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
                "adaptation_id": record.adaptation_id,
                "episode_count": len(plan.episodes),
                "setup_only": True,
                "next_action": "刷新本章，审核故事规划后再创建视觉版本。",
            }
        self._record_episode_plan_success(task_id, summary)

    def _record_story_library_review_success(self, task_id: str, result: dict) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message="故事校验已完成，可在故事库审核后入库",
                result_payload=result,
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                "success",
                STAGE_COMPLETED,
                "故事校验结果已保存",
                _task_event_details(session, task_id),
            )

    def _record_episode_plan_success(self, task_id: str, result: dict) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message="分集与分镜计划已生成",
                result_payload=result,
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                "success",
                STAGE_COMPLETED,
                "分集与分镜计划已保存",
                details=_task_event_details(session, task_id, result),
            )
