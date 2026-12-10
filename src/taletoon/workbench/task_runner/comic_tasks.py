"""Fairy-tale comic episode pipeline, single-page retry and character design sheets."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from taletoon.db.models import PicturebookProject
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    update_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
)
from taletoon.workbench import picturebook_support
from taletoon.workbench.errors import PicturebookStageError
from taletoon.workbench.picturebook_support import (
    _comic_episode_image_failure_message,
    _comic_episode_image_partial_summary,
    _comic_episode_legacy_compatibility_summary,
    _normalize_picturebook_production_scope,
    _resolve_picturebook_episode_scope,
)
from taletoon.workbench.task_store import (
    STAGE_ANALYZING,
    STAGE_COMPLETED,
    _mark_running,
    _task_event_details,
    _worker_supports_keyword,
)


class ComicTasksMixin:
    """Fairy-tale comic episode pipeline, single-page retry and character design sheets."""

    def submit_fairy_tale_comic_episode_pipeline(
        self,
        *,
        project_id: str,
        adaptation_id: str,
        episode_no: int | None = None,
        visual_version_id: str,
        production_scope: str | None = None,
        plan_hash: str | None = None,
        regenerate: bool = False,
        voice: str = "alloy",
        speed: float = 1.08,
        subtitle_mode: str = "bilingual",
        subtitle_style: str = "movie_bottom",
        subtitle_position: str = "bottom_safe",
        subtitle_font_size: str = "medium",
        subtitle_custom_font_size: float | None = None,
        subtitle_safe_margin: int | None = None,
        bgm_asset_path: str | None = None,
        voice_volume: float = 1.0,
        bgm_volume: float = 0.18,
    ) -> dict:
        """Submit the isolated renderer; it never maps comic plans to legacy pages."""
        from taletoon.db.models import FairyTaleVisualVersion, StoryEpisodeRecord
        from taletoon.picturebook.comic_asset_repository import RENDERER
        from taletoon.picturebook.comic_panel_service import list_canonical_comic_pages
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

        legacy_scope = production_scope is None
        normalized_scope = _normalize_picturebook_production_scope(production_scope)
        with session_scope(self._database_url) as session:
            latest = get_latest_adaptation(session, project_id)
            if latest is None or latest.adaptation_id != adaptation_id or latest.status != "confirmed":
                raise ValueError("请使用最新已确认的故事与分集计划")
            if plan_hash and latest.plan_hash != plan_hash:
                raise ValueError("计划已过期，请刷新后重新提交")
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            resolved_episode_no = _resolve_picturebook_episode_scope(
                session,
                project=project,
                adaptation_id=adaptation_id,
                episode_no=episode_no,
                production_scope=normalized_scope,
                legacy_scope=legacy_scope,
            )
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=visual_version_id,
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                    status="approved",
                )
                .one_or_none()
            )
            episode = (
                session.query(StoryEpisodeRecord)
                .filter_by(adaptation_id=adaptation_id, episode_no=resolved_episode_no)
                .one_or_none()
            )
            pages = (
                []
                if episode is None
                else list_canonical_comic_pages(
                    session,
                    episode_id=episode.episode_id,
                    visual_version_id=visual_version_id,
                )
            )
            if visual is None or episode is None or not pages or any(page.status != "confirmed" for page in pages):
                raise ValueError("角色视觉版本或本集漫画页尚未全部确认")
            identity = {
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "episode_id": episode.episode_id,
                "episode_no": resolved_episode_no,
                "production_scope": normalized_scope,
                "plan_hash": plan_hash or latest.plan_hash,
                "renderer": RENDERER,
            }

        worker = self._run_fairy_tale_comic_episode_pipeline
        worker_kwargs = {
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "visual_version_id": visual_version_id,
            "episode_id": identity["episode_id"],
            "episode_no": resolved_episode_no,
            "regenerate": regenerate,
            "voice": voice,
            "speed": speed,
            "subtitle_mode": subtitle_mode,
            "subtitle_style": subtitle_style,
            "subtitle_position": subtitle_position,
            "subtitle_font_size": subtitle_font_size,
            "subtitle_custom_font_size": subtitle_custom_font_size,
            "subtitle_safe_margin": subtitle_safe_margin,
            "bgm_asset_path": bgm_asset_path,
            "voice_volume": voice_volume,
            "bgm_volume": bgm_volume,
        }
        if _worker_supports_keyword(worker, "production_scope"):
            worker_kwargs["production_scope"] = normalized_scope

        return self._submit(
            task_type="fairy_tale_comic_episode_pipeline",
            input_payload={
                "project_id": project_id,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                "subtitle_mode": subtitle_mode,
                "subtitle_style": subtitle_style,
                "subtitle_position": subtitle_position,
                "subtitle_font_size": subtitle_font_size,
                "subtitle_custom_font_size": subtitle_custom_font_size,
                "subtitle_safe_margin": subtitle_safe_margin,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
                **identity,
            },
            input_summary={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "episode_no": resolved_episode_no,
                "production_scope": normalized_scope,
                "visual_version_id": visual_version_id,
                "renderer": RENDERER,
            },
            worker=worker,
            worker_kwargs=worker_kwargs,
            kickoff_message=f"任务已创建，等待生成第 {resolved_episode_no} 集多格漫画短片",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode="fairy_tale_comic_v2",
                extra=identity,
            ),
        )

    def submit_fairy_tale_comic_page_retry(
        self,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        episode_id: str,
        comic_page_id: str,
        plan_hash: str | None = None,
    ) -> dict:
        """Retry one failed image using the page's frozen production contract."""
        from taletoon.db.models import FairyTaleComicPage, FairyTaleVisualVersion
        from taletoon.picturebook.comic_asset_repository import RENDERER
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

        with session_scope(self._database_url) as session:
            latest = get_latest_adaptation(session, project_id)
            if latest is None or latest.adaptation_id != adaptation_id or latest.status != "confirmed":
                raise ValueError("请使用最新已确认的故事与分集计划")
            if plan_hash and latest.plan_hash != plan_hash:
                raise ValueError("计划已过期，请刷新后重新提交")
            page = (
                session.query(FairyTaleComicPage)
                .filter_by(
                    comic_page_id=comic_page_id,
                    episode_id=episode_id,
                    visual_version_id=visual_version_id,
                )
                .one_or_none()
            )
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=visual_version_id,
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                    status="approved",
                )
                .one_or_none()
            )
            if page is None or visual is None or page.status != "confirmed":
                raise ValueError("漫画页或角色视觉版本尚未确认")
            audit = dict(page.visual_audit_json or {})
            if audit.get("status") != "failed":
                raise ValueError("只有图片审核失败的漫画页可以单独重试")
            contract = dict(audit.get("canvas_contract") or {})
            if not contract.get("provider_profile_id"):
                raise ValueError("漫画页缺少冻结的图片模型配置，不能安全重试")
            identity = {
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "episode_id": episode_id,
                "comic_page_id": comic_page_id,
                "plan_hash": plan_hash or latest.plan_hash,
                "prompt_asset_id": page.prompt_asset_id,
                "reference_asset_ids": list(page.reference_asset_ids_json or []),
                "reference_set_hash": str(audit.get("reference_set_hash") or ""),
                "provider_profile_id": str(contract["provider_profile_id"]),
                "renderer": RENDERER,
            }

        return self._submit(
            task_type="fairy_tale_comic_page_retry",
            input_payload={
                "project_id": project_id,
                "generation_mode": "fairy_tale_comic_v2",
                "replan": False,
                **identity,
            },
            input_summary={
                "project_id": project_id,
                "episode_id": episode_id,
                "comic_page_id": comic_page_id,
                "renderer": RENDERER,
            },
            worker=self._run_fairy_tale_comic_page_retry,
            worker_kwargs={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "episode_id": episode_id,
                "comic_page_id": comic_page_id,
            },
            kickoff_message=f"任务已创建，等待重新生成第 {comic_page_id} 页图片",
            kickoff_details={
                "project_id": project_id,
                "episode_id": episode_id,
                "comic_page_id": comic_page_id,
                "replan": False,
            },
        )

    def submit_fairy_tale_character_designs(
        self,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        character_ids: list[str] | None = None,
        sheet_ids: list[str] | None = None,
        regenerate: bool = False,
    ) -> dict:
        """Queue character turnaround-sheet generation so progress is observable."""
        from taletoon.db.models import FairyTaleVisualVersion
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

        with session_scope(self._database_url) as session:
            latest = get_latest_adaptation(session, project_id)
            if latest is None or latest.adaptation_id != adaptation_id or latest.status != "confirmed":
                raise ValueError("请先确认最新的完整故事和分镜计划")
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=visual_version_id,
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                )
                .one_or_none()
            )
            if visual is None:
                raise ValueError("角色视觉版本不存在")
            if visual.status == "approved":
                raise ValueError("角色视觉版本已确认，不能原地重生设定板")
        return self._submit(
            task_type="fairy_tale_character_designs",
            input_payload={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "character_ids": character_ids or [],
                "sheet_ids": sheet_ids or [],
                "regenerate": regenerate,
            },
            input_summary={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
            },
            worker=self._run_fairy_tale_character_designs,
            worker_kwargs={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "character_ids": character_ids,
                "sheet_ids": sheet_ids,
                "regenerate": regenerate,
            },
            kickoff_message="任务已创建，等待重新生成角色三视图设定板"
            if regenerate
            else "任务已创建，等待生成角色三视图设定板",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode="fairy_tale_comic_v2",
                extra={"adaptation_id": adaptation_id, "visual_version_id": visual_version_id},
            ),
        )

    def _run_fairy_tale_comic_episode_pipeline(
        self,
        task_id: str,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        episode_id: str,
        episode_no: int,
        regenerate: bool,
        voice: str,
        speed: float,
        subtitle_mode: str,
        subtitle_style: str = "movie_bottom",
        subtitle_position: str = "bottom_safe",
        subtitle_font_size: str = "medium",
        subtitle_custom_font_size: float | None = None,
        subtitle_safe_margin: int | None = None,
        bgm_asset_path: str | None,
        voice_volume: float,
        bgm_volume: float,
    ) -> None:
        from taletoon.picturebook.comic_page_image_service import generate_comic_page_images
        from taletoon.picturebook.comic_panel_video_composer import compose_comic_episode_video
        from taletoon.picturebook.comic_segment_tts_service import generate_comic_segment_tts
        from taletoon.picturebook.fairy_tale_reporting import write_fairy_tale_outputs

        with session_scope(self._database_url) as session:
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={
                        "adaptation_id": adaptation_id,
                        "visual_version_id": visual_version_id,
                        "episode_id": episode_id,
                        "episode_no": episode_no,
                    },
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(
                session,
                project_id,
                require_image_model=True,
                require_tts_model=True,
            )
            progress("validating", "info", f"校验第 {episode_no} 集字幕配置与故事片段", {"episode_no": episode_no})
            progress(
                "planning_segments",
                "info",
                f"第 1/4 步：生成第 {episode_no} 集多格漫画页图片",
                {"episode_no": episode_no},
            )
            image_summary = generate_comic_page_images(
                session,
                project_id=project_id,
                adaptation_id=adaptation_id,
                visual_version_id=visual_version_id,
                episode_id=episode_id,
                regenerate=regenerate,
                progress=progress,
            )
            if image_summary["failed_pages"]:
                summary = _comic_episode_image_partial_summary(
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                    visual_version_id=visual_version_id,
                    episode_id=episode_id,
                    episode_no=episode_no,
                    image_summary=image_summary,
                )
                if int(image_summary.get("generated") or 0) > 0:
                    session.commit()
                    self._record_success_comic_episode_partial(task_id, summary)
                    return
                # Raw attempts and failed audits are diagnostics, not disposable
                # work. Persist them before raising out of session_scope.
                session.commit()
                raise PicturebookStageError(
                    _comic_episode_image_failure_message(episode_no, image_summary),
                    summary=summary,
                )
            if image_summary.get("legacy_unverified_pages"):
                summary = _comic_episode_legacy_compatibility_summary(
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                    visual_version_id=visual_version_id,
                    episode_id=episode_id,
                    episode_no=episode_no,
                    image_summary=image_summary,
                )
                session.commit()
                self._record_success_comic_episode_partial(task_id, summary)
                return
            from taletoon.db.models import FairyTaleComicPanel, FairyTaleNarrativeSegment
            from taletoon.picturebook.comic_panel_service import list_canonical_comic_pages
            from taletoon.picturebook.comic_subtitle_service import SubtitleQualityError, validate_narrative_repeats

            planned_segments = []
            for page in list_canonical_comic_pages(
                session,
                episode_id=episode_id,
                visual_version_id=visual_version_id,
                status="confirmed",
            ):
                panels = session.scalars(
                    select(FairyTaleComicPanel)
                    .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
                    .order_by(FairyTaleComicPanel.panel_no)
                ).all()
                for panel in panels:
                    segments = session.scalars(
                        select(FairyTaleNarrativeSegment)
                        .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                        .order_by(FairyTaleNarrativeSegment.segment_no)
                    ).all()
                    planned_segments.extend(
                        {
                            "segment_id": segment.segment_id,
                            "subtitle_en": segment.subtitle_en,
                            "tts_text_en": segment.tts_text_en,
                            "intentional_repeat": segment.intentional_repeat,
                        }
                        for segment in segments
                    )
            try:
                validate_narrative_repeats(planned_segments)
            except SubtitleQualityError as exc:
                raise PicturebookStageError(f"第 {episode_no} 集字幕质量门禁未通过：{exc}") from exc
            progress(
                "generating_tts",
                "info",
                f"第 2/4 步：生成第 {episode_no} 集片段配音",
                {"episode_no": episode_no, "subtitle_mode": subtitle_mode},
            )
            tts_summary = generate_comic_segment_tts(
                session,
                project_id=project_id,
                adaptation_id=adaptation_id,
                visual_version_id=visual_version_id,
                episode_id=episode_id,
                voice=voice,
                speed=speed,
                regenerate=regenerate,
                subtitle_config={
                    "subtitle_mode": subtitle_mode,
                    "subtitle_style": subtitle_style,
                    "subtitle_position": subtitle_position,
                    "subtitle_font_size": subtitle_font_size,
                    "subtitle_custom_font_size": subtitle_custom_font_size,
                    "subtitle_safe_margin": subtitle_safe_margin,
                },
            )
            if tts_summary["failed_segments"]:
                raise PicturebookStageError(
                    f"第 {episode_no} 集配音阶段失败：成功 {tts_summary['generated']}，"
                    f"失败 {len(tts_summary['failed_segments'])}，跳过 {tts_summary['skipped']}。"
                )
            progress(
                "building_timeline",
                "info",
                f"第 3/4 步：建立第 {episode_no} 集音画时间轴",
                {"episode_no": episode_no, "tts": tts_summary},
            )
            progress(
                "rendering_subtitles",
                "info",
                f"第 4/4 步：渲染字幕并合成第 {episode_no} 集漫画短视频",
                {"episode_no": episode_no},
            )
            video_summary = compose_comic_episode_video(
                session,
                project_id=project_id,
                adaptation_id=adaptation_id,
                visual_version_id=visual_version_id,
                episode_id=episode_id,
                episode_no=episode_no,
                subtitle_mode=subtitle_mode,
                subtitle_style=subtitle_style,
                subtitle_position=subtitle_position,
                subtitle_font_size=subtitle_font_size,
                subtitle_custom_font_size=subtitle_custom_font_size,
                subtitle_safe_margin=subtitle_safe_margin,
                bgm_asset_path=bgm_asset_path,
                voice_volume=voice_volume,
                bgm_volume=bgm_volume,
            ).model_dump()
            progress(
                "quality_check",
                "info",
                f"检查第 {episode_no} 集字幕、音频引用和视频产物",
                {"episode_no": episode_no, "video": video_summary},
            )
            outputs = write_fairy_tale_outputs(session, project_id=project_id, adaptation_id=adaptation_id)
            outputs["report_path"] = outputs["episode_report_paths"].get(episode_no) or outputs.get("report_path")
            session.commit()
        summary = {
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "visual_version_id": visual_version_id,
            "episode_id": episode_id,
            "episode_no": episode_no,
            "images": image_summary,
            "tts": tts_summary,
            "video": video_summary,
            **outputs,
        }
        self._record_success(task_id, summary, Path(outputs["report_path"]))

    def _run_fairy_tale_comic_page_retry(
        self,
        task_id: str,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        episode_id: str,
        comic_page_id: str,
    ) -> None:
        from taletoon.picturebook.comic_page_image_service import generate_comic_page_images

        with session_scope(self._database_url) as session:
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={
                        "adaptation_id": adaptation_id,
                        "visual_version_id": visual_version_id,
                        "episode_id": episode_id,
                        "comic_page_id": comic_page_id,
                    },
                ),
            )
            _mark_running(session, task_id)
            progress("analyzing", "info", f"正在重新生成第 {comic_page_id} 页图片", {"comic_page_id": comic_page_id})
            summary = generate_comic_page_images(
                session,
                project_id=project_id,
                adaptation_id=adaptation_id,
                visual_version_id=visual_version_id,
                episode_id=episode_id,
                comic_page_ids=[comic_page_id],
                regenerate=True,
            )
            if summary["failed_pages"]:
                session.commit()
                raise PicturebookStageError(
                    f"第 {comic_page_id} 页图片重试失败：{summary['failed_page_details'][0].get('error', '未知错误')}",
                    summary=summary,
                )
            session.commit()
        self._record_page_retry_success(task_id, summary)

    def _record_page_retry_success(self, task_id: str, summary: dict) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message="单页图片已重新生成，未触发其他页面、配音或视频合成",
                result_payload=summary,
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="success",
                stage=STAGE_COMPLETED,
                message="单页图片重试完成",
                details=dict(summary),
            )

    def _run_fairy_tale_character_designs(
        self,
        task_id: str,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        character_ids: list[str] | None,
        sheet_ids: list[str] | None,
        regenerate: bool,
    ) -> None:
        from taletoon.picturebook.character_design_service import generate_character_design_sheets

        with session_scope(self._database_url) as session:
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={"adaptation_id": adaptation_id, "visual_version_id": visual_version_id},
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(session, project_id, require_image_model=True)
            progress(STAGE_ANALYZING, "info", "正在生成角色三视图设定板", {"visual_version_id": visual_version_id})
            summary = generate_character_design_sheets(
                session,
                project_id=project_id,
                visual_version_id=visual_version_id,
                character_ids=character_ids,
                sheet_ids=sheet_ids,
                regenerate=regenerate,
            )
            if summary["failed_sheets"]:
                details = summary.get("failed_sheet_details") or []
                reason = ""
                if details:
                    labels = [
                        f"{item.get('character_id')}/{item.get('form_key')}：{item.get('error_type')} {item.get('error_detail')}"
                        for item in details[:3]
                    ]
                    reason = "失败原因：" + "；".join(labels)
                raise PicturebookStageError(
                    f"角色设定图生成失败：成功 {summary['generated']}，"
                    f"失败 {len(summary['failed_sheets'])}，跳过 {summary['skipped']}。"
                    f"{reason}"
                )
            session.commit()
        summary.update(
            {
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
            }
        )
        self._record_success_character_designs(task_id, summary)

    def _record_success_character_designs(self, task_id: str, summary: dict) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message=(
                    f"角色设定板已生成：生成 {summary.get('generated', 0)}，跳过 {summary.get('skipped', 0)}"
                ),
                result_payload=summary,
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="success",
                stage=STAGE_COMPLETED,
                message=(f"角色设定板生成完成：生成 {summary.get('generated', 0)} · 跳过 {summary.get('skipped', 0)}"),
                details=_task_event_details(session, task_id, dict(summary)),
            )

    def _record_success_comic_episode_partial(self, task_id: str, summary: dict) -> None:
        with session_scope(self._database_url) as session:
            message = _comic_episode_image_failure_message(
                int(summary.get("episode_no") or 0),
                dict(summary.get("images") or {}),
            )
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message=message,
                result_payload=summary,
                warnings=list(summary.get("warnings") or []),
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="error",
                stage=STAGE_ANALYZING,
                message=message,
                details=_task_event_details(session, task_id, dict(summary)),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_COMPLETED,
                message="已保留成功生成的漫画页图片，后续配音与视频已停止，请重试失败页。",
                details=_task_event_details(session, task_id, dict(summary)),
            )
