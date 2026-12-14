"""Production-graph node handlers for planning stages and quality gates."""

from __future__ import annotations

from typing import Any

from taletoon.db.models import PicturebookProject
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
)
from taletoon.workbench.automatic_support import _automatic_task_is_owned
from taletoon.workbench.errors import CharacterDesignStageError
from taletoon.workbench.picturebook_support import (
    _character_design_failure_message,
    _require_producible_story_plan,
    _select_approved_visual_version,
    _serialize_character_entries,
)
from taletoon.workbench.task_store import _get_task, _task_event_details


class PlanningNodeHandlersMixin:
    """Production-graph node handlers for planning stages and quality gates."""

    def _register_default_production_node_handlers(self) -> None:
        self.register_production_node_handlers(
            {
                "story_plan": self._handle_confirmed_story_plan_node,
                "validating": self._handle_automatic_validating_node,
                "planning_story": self._handle_confirmed_story_plan_node,
                "planning_storyboard": self._handle_automatic_storyboard_planning_node,
                "planning_comic_pages": self._handle_automatic_comic_page_planning_node,
                "script_review": self._handle_script_review_node,
                "character_design": self._handle_confirmed_character_design_node,
                "localization_script": self._handle_localization_script_node,
                "comic_page_image": self._handle_comic_page_image_node,
                "cover_generation": self._handle_cover_generation_node,
                "channel_intro": self._handle_channel_intro_node,
                "tts_segment": self._handle_tts_segment_node,
                "subtitle_timeline": self._handle_subtitle_timeline_node,
                "video_compose": self._handle_video_compose_node,
                "quality_check": self._handle_quality_check_node,
                "localize_and_deliver": self._handle_automatic_localize_and_deliver_node,
                "story_quality_gate": self._handle_automatic_quality_gate_node,
                "storyboard_quality_gate": self._handle_automatic_quality_gate_node,
                "character_quality_gate": self._handle_automatic_quality_gate_node,
                "comic_page_quality_gate": self._handle_automatic_quality_gate_node,
            }
        )

    def _handle_script_review_node(self, **context: Any) -> dict[str, Any]:
        """Wait for a person to confirm the script; pass when confirmation is off or given."""
        from taletoon.picturebook.script_review import ScriptReviewPending, confirmation_pending

        with session_scope(self._database_url) as session:
            task = _get_task(session, str(context["task_id"]))
            payload = dict(task.input_payload or {}) if task is not None else {}
        if confirmation_pending(payload):
            raise ScriptReviewPending()
        return {"artifact_ids": []}

    def _handle_confirmed_story_plan_node(self, **context: Any) -> dict[str, Any]:
        if not self._is_autonomous_production_task(str(context["task_id"])):
            if context.get("automatic_stage"):
                raise ValueError("自动生产任务不存在")
            return {"artifact_ids": []}
        from taletoon.picturebook.fairy_tale_repositories import (
            confirm_adaptation,
            create_story_adaptation,
            get_latest_adaptation,
            list_episodes,
        )
        from taletoon.picturebook.fairy_tale_service import (
            _runtime_chat_json,
            build_adaptation_draft,
            build_episode_plan,
            compute_plan_hash,
        )
        from taletoon.story_library.source_resolver import resolve_story_library_source

        with session_scope(self._database_url) as session:
            task = _get_task(session, str(context["task_id"]))
            project = session.query(PicturebookProject).filter_by(project_id=str(context["project_id"])).one_or_none()
            if task is None or project is None:
                raise ValueError("自动生产项目不存在")
            existing = get_latest_adaptation(session, project.project_id)
            if (
                existing is not None
                and existing.status == "confirmed"
                and list_episodes(session, existing.adaptation_id)
            ):
                return {"artifact_ids": []}
            brief = dict(project.story_brief or {})
            source_id = str((task.input_payload or {}).get("source_id") or brief.get("source_id") or "")
            source = resolve_story_library_source(
                session,
                source_id,
                approved_version_id=brief.get("story_library_version_id"),
            )
            if source is None:
                from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

                source = get_fairy_tale_source(source_id)
            settings_snapshot = dict((task.input_payload or {}).get("settings_snapshot") or {})
            llm_telemetry: list[dict[str, Any]] = []

            def persist_llm_telemetry() -> None:
                for telemetry in llm_telemetry:
                    append_workbench_task_event(
                        session,
                        task.task_id,
                        "info" if telemetry["outcome"] == "succeeded" else "warning",
                        "story_plan",
                        "LLM 规划性能记录",
                        _task_event_details(session, task.task_id, telemetry),
                    )

            planning_chat_json = self._automatic_provider_seams.planning_chat_json or _runtime_chat_json
            try:
                draft = build_adaptation_draft(
                    source_id=source_id,
                    age_range=str(brief.get("age_range") or project.age_range or "3-5"),
                    narration_language="en",
                    pacing_preference=str(settings_snapshot.get("pacing") or "auto"),
                    adaptation_strength=str(settings_snapshot.get("adaptation_strength") or "source_faithful"),
                    chat_json_fn=planning_chat_json,
                    allow_preview_fallback=False,
                    source_override=source,
                    telemetry_callback=llm_telemetry.append,
                ).model_copy(update={"source_version_id": source.source_version})
                plan = build_episode_plan(
                    draft,
                    pacing_preference=draft.pacing_preference,
                    chat_json_fn=planning_chat_json,
                    telemetry_callback=llm_telemetry.append,
                )
            except Exception:
                persist_llm_telemetry()
                session.commit()
                raise
            persist_llm_telemetry()
            if plan.error is not None:
                # Preserve failure telemetry before the planning error rolls back
                # this transaction and leaves the task retryable.
                session.commit()
            _require_producible_story_plan(plan)
            record = create_story_adaptation(
                session,
                project_id=project.project_id,
                draft=plan,
                plan_hash=compute_plan_hash(plan),
            )
            confirm_adaptation(session, record.adaptation_id)
        return {"artifact_ids": []}

    def _handle_automatic_validating_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import (
            FairyTaleVisualVersion,
            PicturebookDeliveryVariant,
            StoryAdaptationRecord,
            StoryEpisodeRecord,
        )
        from taletoon.picturebook.fairy_tale_automation import load_automation_task_snapshot

        task_id = str(context.get("task_id") or "")
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            project_id = str(context.get("project_id") or "")
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if task is None or project is None or not _automatic_task_is_owned(task.task_type, task.input_payload):
                raise ValueError("自动生产任务或项目不存在")
            if project.generation_mode != "fairy_tale_comic_v2":
                raise ValueError("自动生产项目模式不受支持")
            snapshot = load_automation_task_snapshot(dict(task.input_payload or {}).get("automation_snapshot") or {})
            if snapshot.project_id != project_id:
                raise ValueError("自动生产项目锁定不一致")
            chapter_key = str(context.get("chapter_key") or "")
            if chapter_key not in snapshot.chapter_keys:
                raise ValueError("自动生产章节不在任务锁定范围内")
            lock = snapshot.chapter_locks.get(chapter_key)
            if lock is None:
                # Planning may begin before adaptation/episode/visual locks exist.
                if any(getattr(snapshot, key) for key in ("adaptation_id", "episode_id", "visual_version_id")):
                    raise ValueError("自动生产章节锁定缺失")
                return {"validated": True, "planning_only": True, "artifact_ids": []}
            required = {
                "adaptation_id": lock.adaptation_id,
                "episode_id": lock.episode_id,
                "visual_version_id": lock.visual_version_id,
                "delivery_variant_id": lock.delivery_variant_id,
            }
            if any(not str(value or "").strip() for value in required.values()):
                raise ValueError("自动生产章节锁定不完整")
            adaptation = (
                session.query(StoryAdaptationRecord)
                .filter_by(
                    adaptation_id=lock.adaptation_id,
                    project_id=project_id,
                    source_id=chapter_key,
                    status="confirmed",
                )
                .one_or_none()
            )
            episode = (
                session.query(StoryEpisodeRecord)
                .filter_by(
                    episode_id=lock.episode_id,
                    adaptation_id=lock.adaptation_id,
                    status="confirmed",
                )
                .one_or_none()
            )
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=lock.visual_version_id,
                    project_id=project_id,
                    adaptation_id=lock.adaptation_id,
                    status="approved",
                )
                .one_or_none()
            )
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(
                    delivery_variant_id=lock.delivery_variant_id,
                    project_id=project_id,
                )
                .one_or_none()
            )
            if adaptation is None or episode is None or visual is None or variant is None:
                raise ValueError("自动生产章节锁定与数据库记录不一致")
            if snapshot.adaptation_id and snapshot.adaptation_id != lock.adaptation_id:
                raise ValueError("自动生产 adaptation 锁定不一致")
            if snapshot.episode_id and snapshot.episode_id != lock.episode_id:
                raise ValueError("自动生产 episode 锁定不一致")
            if snapshot.visual_version_id and snapshot.visual_version_id != lock.visual_version_id:
                raise ValueError("自动生产 visual 锁定不一致")
            payload = dict(task.input_payload or {})
            if payload.get("chapter_key") and payload["chapter_key"] != chapter_key:
                raise ValueError("自动生产章节请求不一致")
            if payload.get("config_hash") and snapshot.config_hash != payload["config_hash"]:
                raise ValueError("自动生产 config 锁定不一致")
            if adaptation.source_version_id and snapshot.story_version_id not in {
                "legacy",
                adaptation.source_version_id,
            }:
                raise ValueError("自动生产故事版本锁定不一致")
        return {"validated": True, "artifact_ids": []}

    def _handle_automatic_storyboard_planning_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import StoryAdaptationRecord, StoryboardFrameRecord, StoryEpisodeRecord

        with session_scope(self._database_url) as session:
            adaptation = (
                session.query(StoryAdaptationRecord)
                .filter_by(
                    project_id=str(context["project_id"]),
                    source_id=str(context.get("chapter_key") or ""),
                    status="confirmed",
                )
                .one_or_none()
            )
            if adaptation is None:
                raise RuntimeError("故事规划尚未确认，不能生成分镜")
            episodes = (
                session.query(StoryEpisodeRecord)
                .filter_by(adaptation_id=adaptation.adaptation_id, status="confirmed")
                .all()
            )
            episode_ids = [episode.episode_id for episode in episodes]
            frame_count = (
                session.query(StoryboardFrameRecord).filter(StoryboardFrameRecord.episode_id.in_(episode_ids)).count()
                if episode_ids
                else 0
            )
            if not episodes or frame_count <= 0:
                raise RuntimeError("已确认故事缺少可生产分镜")
        return {"planned": True, "artifact_ids": []}

    def _handle_automatic_comic_page_planning_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleComicPage, FairyTaleVisualVersion

        with session_scope(self._database_url) as session:
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=str(context.get("visual_version_id") or ""),
                    project_id=str(context["project_id"]),
                    status="approved",
                )
                .one_or_none()
            )
            episode_id = str(context.get("episode_id") or "")
            pages = (
                session.query(FairyTaleComicPage)
                .filter_by(
                    visual_version_id=getattr(visual, "visual_version_id", None),
                    episode_id=episode_id,
                    status="confirmed",
                )
                .all()
                if visual is not None and episode_id
                else []
            )
            if visual is None or not pages:
                raise RuntimeError("目标视觉版本或剧集缺少已确认漫画页")
        return {"planned": True, "artifact_ids": []}

    def _handle_confirmed_character_design_node(self, **context: Any) -> dict[str, Any]:
        if not self._is_autonomous_production_task(str(context["task_id"])):
            return {"artifact_ids": []}
        from taletoon.db.models import FairyTaleComicPage, FairyTaleVisualVersion
        from taletoon.picturebook.character_design_service import generate_character_design_sheets
        from taletoon.picturebook.comic_panel_service import (
            approve_visual_version,
            confirm_comic_page,
            create_comic_pages,
            create_visual_version,
            rewrite_chinese_subtitles,
        )
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation
        from taletoon.picturebook.fairy_tale_service import _runtime_chat_json

        with session_scope(self._database_url) as session:
            task = _get_task(session, str(context["task_id"]))
            if task is None:
                raise ValueError("自动生产任务不存在")
            project_id = str(context["project_id"])
            adaptation = get_latest_adaptation(session, project_id)
            if adaptation is None or adaptation.status != "confirmed":
                raise RuntimeError("完整故事规划尚未完成")
            visual = _select_approved_visual_version(
                session,
                project_id=project_id,
                adaptation_id=adaptation.adaptation_id,
                locked_visual_version_id=str(context.get("visual_version_id") or "") or None,
            )
            if visual is None:
                # Keep a draft visual version across a partial provider failure.
                # Successful sheets are committed before the failed node is
                # marked retryable, so recovery can skip them and retry only
                # missing sheets instead of starting a new visual contract.
                visual = (
                    session.query(FairyTaleVisualVersion)
                    .filter_by(
                        project_id=project_id,
                        adaptation_id=adaptation.adaptation_id,
                        status="draft",
                    )
                    .order_by(FairyTaleVisualVersion.id.desc())
                    .first()
                )
                if visual is None:
                    settings_snapshot = dict((task.input_payload or {}).get("settings_snapshot") or {})
                    visual = create_visual_version(
                        session,
                        project_id=project_id,
                        adaptation_id=adaptation.adaptation_id,
                        characters=_serialize_character_entries(adaptation.character_bible_json or []),
                        style_preset=str(
                            settings_snapshot.get("visual_style_preset") or "european_fairy_tale_comic_v1"
                        ),
                        visual_style=str(settings_snapshot.get("visual_style") or ""),
                        character_visual_direction=str(settings_snapshot.get("character_visual_direction") or ""),
                        reference_report_id=(
                            str(settings_snapshot["reference_report_id"])
                            if settings_snapshot.get("reference_report_id")
                            else None
                        ),
                    )
                summary = generate_character_design_sheets(
                    session,
                    project_id=project_id,
                    visual_version_id=visual.visual_version_id,
                    provider=self._automatic_provider_seams.image_provider,
                )
                if summary["failed_sheets"]:
                    session.commit()
                    raise CharacterDesignStageError(
                        _character_design_failure_message(summary),
                        summary={"character_design": summary},
                    )
                approve_visual_version(session, visual.visual_version_id)
            pages = (
                session.query(FairyTaleComicPage)
                .filter_by(
                    visual_version_id=visual.visual_version_id,
                    status="confirmed",
                )
                .all()
            )
            if not pages:

                def rewrite_chinese(frames: list[dict[str, Any]]) -> dict[str, Any]:
                    result = (self._automatic_provider_seams.planning_chat_json or _runtime_chat_json)(
                        [
                            {"role": "system", "content": "你是儿童故事双语编辑。只输出 JSON。"},
                            {
                                "role": "user",
                                "content": "为每条事实驱动的分镜写自然、适合小学儿童朗读的中文故事旁白。保留 source_fact_ids 对应的因果和动作；中文独立写作，禁止逐词翻译英文，不得省略，不得保留英文。返回 {items:[{frame_id,subtitle_zh}]}："
                                + str(frames),
                            },
                        ]
                    )
                    return result if isinstance(result, dict) else {}

                rewrite_chinese_subtitles(
                    session,
                    adaptation_id=adaptation.adaptation_id,
                    rewrite=rewrite_chinese,
                )
                pages = create_comic_pages(
                    session,
                    adaptation_id=adaptation.adaptation_id,
                    visual_version_id=visual.visual_version_id,
                )
                for page in pages:
                    confirm_comic_page(session, page.comic_page_id)
        return {"artifact_ids": []}

    def _handle_automatic_quality_gate_node(self, **context: Any) -> dict[str, Any]:
        """Run the persisted automatic gate and reject absent evidence."""
        from taletoon.picturebook.fairy_tale_quality import evaluate_automatic_quality_gate

        stage = {
            "story_quality_gate": "story",
            "storyboard_quality_gate": "storyboard",
            "character_quality_gate": "characters",
            "comic_page_quality_gate": "comic_pages",
        }.get(str(context["node_type"]))
        if stage is None:
            raise RuntimeError(f"不支持的自动质量门禁节点: {context['node_type']}")
        with session_scope(self._database_url) as session:
            locked_snapshot = {
                "adaptation_id": context.get("adaptation_id"),
                "episode_id": context.get("episode_id"),
                "visual_version_id": context.get("visual_version_id"),
            }
            gate_kwargs = {"stage": stage}
            if any(value not in (None, "") for value in locked_snapshot.values()):
                gate_kwargs["locked_snapshot"] = locked_snapshot
            result = evaluate_automatic_quality_gate(session, str(context["project_id"]), **gate_kwargs)
            if result.get("passed") is not True:
                issues = ", ".join(str(issue) for issue in result.get("issues") or [])
                raise RuntimeError(f"自动质量门禁未通过 ({stage}): {issues or 'no explicit pass evidence'}")
            return result
