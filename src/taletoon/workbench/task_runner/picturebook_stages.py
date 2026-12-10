"""Legacy per-stage picture-book tasks: images, TTS, video, full and episode pipelines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from taletoon.db.models import PicturebookProject
from taletoon.db.session import session_scope
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
    ensure_picturebook_quality_gate,
    get_picturebook_generation_mode,
)
from taletoon.workbench import picturebook_support
from taletoon.workbench.picturebook_support import (
    _normalize_picturebook_production_scope,
    _raise_if_picturebook_stage_failed,
    _resolve_picturebook_episode_scope,
)
from taletoon.workbench.task_store import STAGE_ANALYZING, _mark_running


class PicturebookStagesMixin:
    """Legacy per-stage picture-book tasks: images, TTS, video, full and episode pipelines."""

    def submit_picturebook_images(
        self,
        *,
        project_id: str,
        story_template_id: str | None = None,
        story_plan_version: str | None = None,
        plan_hash: str | None = None,
        page_ids: list[str] | None = None,
        regenerate: bool = False,
    ) -> dict:
        generation_mode = self._picturebook_generation_mode(project_id)
        identity = self._picturebook_plan_identity(project_id, story_template_id, story_plan_version, plan_hash)
        return self._submit(
            task_type="picturebook_images",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "page_ids": page_ids or [],
                "regenerate": regenerate,
                **identity,
            },
            input_summary={"project_id": project_id, "generation_mode": generation_mode},
            worker=self._run_picturebook_images,
            worker_kwargs={"project_id": project_id, "page_ids": page_ids, "regenerate": regenerate},
            kickoff_message="任务已创建，等待生成绘本图片",
            kickoff_details=build_picturebook_event_details(project_id=project_id, generation_mode=generation_mode),
        )

    def submit_picturebook_tts(
        self,
        *,
        project_id: str,
        story_template_id: str | None = None,
        story_plan_version: str | None = None,
        plan_hash: str | None = None,
        page_ids: list[str] | None = None,
        regenerate: bool = False,
        voice: str = "alloy",
        speed: float = 0.85,
    ) -> dict:
        generation_mode = self._picturebook_generation_mode(project_id)
        identity = self._picturebook_plan_identity(project_id, story_template_id, story_plan_version, plan_hash)
        return self._submit(
            task_type="picturebook_tts",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "page_ids": page_ids or [],
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                **identity,
            },
            input_summary={"project_id": project_id, "generation_mode": generation_mode, "voice": voice},
            worker=self._run_picturebook_tts,
            worker_kwargs={
                "project_id": project_id,
                "page_ids": page_ids,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
            },
            kickoff_message="任务已创建，等待生成绘本配音",
            kickoff_details=build_picturebook_event_details(project_id=project_id, generation_mode=generation_mode),
        )

    def submit_picturebook_video(
        self,
        *,
        project_id: str,
        story_template_id: str | None = None,
        story_plan_version: str | None = None,
        plan_hash: str | None = None,
        subtitle_mode: str = "english_only",
        bgm_asset_path: str | None = None,
        voice_volume: float = 1.0,
        bgm_volume: float = 0.18,
    ) -> dict:
        generation_mode = self._picturebook_generation_mode(project_id)
        identity = self._picturebook_plan_identity(project_id, story_template_id, story_plan_version, plan_hash)
        return self._submit(
            task_type="picturebook_video",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "subtitle_mode": subtitle_mode,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
                **identity,
            },
            input_summary={"project_id": project_id, "generation_mode": generation_mode},
            worker=self._run_picturebook_video,
            worker_kwargs={
                "project_id": project_id,
                "subtitle_mode": subtitle_mode,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
            },
            kickoff_message="任务已创建，等待合成绘本短视频",
            kickoff_details=build_picturebook_event_details(project_id=project_id, generation_mode=generation_mode),
        )

    def submit_picturebook_full_pipeline(
        self,
        *,
        project_id: str,
        story_template_id: str | None = None,
        story_plan_version: str | None = None,
        plan_hash: str | None = None,
        regenerate: bool = False,
        voice: str = "alloy",
        speed: float = 0.85,
        subtitle_mode: str = "english_only",
        bgm_asset_path: str | None = None,
        voice_volume: float = 1.0,
        bgm_volume: float = 0.18,
    ) -> dict:
        generation_mode = self._picturebook_generation_mode(project_id)
        identity = self._picturebook_plan_identity(project_id, story_template_id, story_plan_version, plan_hash)
        return self._submit(
            task_type="picturebook_full_pipeline",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                "subtitle_mode": subtitle_mode,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
                **identity,
            },
            input_summary={"project_id": project_id, "generation_mode": generation_mode},
            worker=self._run_picturebook_full_pipeline,
            worker_kwargs={
                "project_id": project_id,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                "subtitle_mode": subtitle_mode,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
            },
            kickoff_message="任务已创建，等待一键生成绘本短视频",
            kickoff_details=build_picturebook_event_details(project_id=project_id, generation_mode=generation_mode),
        )

    def submit_picturebook_episode_pipeline(
        self,
        *,
        project_id: str,
        adaptation_id: str,
        episode_no: int | None = None,
        production_scope: str | None = None,
        plan_hash: str | None = None,
        visual_version_id: str | None = None,
        regenerate: bool = False,
        voice: str = "alloy",
        speed: float = 0.85,
        subtitle_mode: str = "bilingual_burned_in",
        bgm_asset_path: str | None = None,
        voice_volume: float = 1.0,
        bgm_volume: float = 0.18,
    ) -> dict:
        """Submit an episode-scoped fairy-tale pipeline: map confirmed storyboard
        frames to ``PicturebookPage``, then run image/TTS/video for that episode only.
        Unconfirmed, stale-hash, or quality-blocked episodes are rejected before any
        provider call."""
        if visual_version_id:
            raise ValueError(
                "已确认漫画视觉版本必须使用 fairy_tale_comic_episode_pipeline；历史帧级任务不能生产多格漫画页"
            )
        from taletoon.picturebook.fairy_tale_production import (
            episode_is_production_ready,
            map_episode_to_pages,
            page_ids_for_episode,
        )

        legacy_scope = production_scope is None
        normalized_scope = _normalize_picturebook_production_scope(production_scope)
        with session_scope(self._database_url) as session:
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
            ready = episode_is_production_ready(
                session, project_id=project_id, adaptation_id=adaptation_id, episode_no=resolved_episode_no
            )
            # The legacy endpoint historically accepted confirmed adaptations
            # before episode rows were migrated to the newer confirmed state.
            # Keep that read/submit contract; explicit production scopes use
            # the stricter readiness gate.
            if not ready and not legacy_scope:
                raise ValueError("剧集未确认、计划已过期或故事质量未通过，不能提交生产")
            # stale-hash guard against the latest adaptation
            from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

            latest_adaptation = get_latest_adaptation(session, project_id)
            if latest_adaptation is not None and latest_adaptation.adaptation_id != adaptation_id:
                raise ValueError("存在更新的改编版本，请基于最新版本重新提交任务")
            if (
                plan_hash
                and latest_adaptation
                and latest_adaptation.plan_hash
                and latest_adaptation.plan_hash != plan_hash
            ):
                raise ValueError("计划已过期，请基于最新版本重新提交任务")
            # non-destructive mapping: create episode pages now so the worker has targets
            existing = page_ids_for_episode(session, project_id=project_id, episode_no=resolved_episode_no)
            if not existing or regenerate:
                map_episode_to_pages(
                    session,
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                    episode_no=resolved_episode_no,
                    visual_version_id=visual_version_id,
                )
            generation_mode = get_picturebook_generation_mode(session, project_id)
            identity = {
                "adaptation_id": adaptation_id,
                "episode_no": resolved_episode_no,
                "production_scope": normalized_scope,
                "plan_hash": plan_hash or (latest_adaptation.plan_hash if latest_adaptation else None),
                "visual_version_id": visual_version_id,
            }

        return self._submit(
            task_type="picturebook_episode_pipeline",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "adaptation_id": adaptation_id,
                "episode_no": resolved_episode_no,
                "visual_version_id": visual_version_id,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                "subtitle_mode": subtitle_mode,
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
                "generation_mode": generation_mode,
            },
            worker=self._run_picturebook_episode_pipeline,
            worker_kwargs={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "episode_no": resolved_episode_no,
                "production_scope": normalized_scope,
                "visual_version_id": visual_version_id,
                "regenerate": regenerate,
                "voice": voice,
                "speed": speed,
                "subtitle_mode": subtitle_mode,
                "bgm_asset_path": bgm_asset_path,
                "voice_volume": voice_volume,
                "bgm_volume": bgm_volume,
            },
            kickoff_message=f"任务已创建，等待生成第 {resolved_episode_no} 集",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode=generation_mode,
                extra={"episode_no": resolved_episode_no, "production_scope": normalized_scope},
            ),
        )

    def _picturebook_generation_mode(self, project_id: str) -> str:
        with session_scope(self._database_url) as session:
            return get_picturebook_generation_mode(session, project_id)

    def _picturebook_plan_identity(
        self,
        project_id: str,
        story_template_id: str | None,
        story_plan_version: str | None,
        plan_hash: str | None,
    ) -> dict[str, Any]:
        """Reject tasks submitted against a stale story plan, while preserving legacy tasks."""
        from taletoon.picturebook.repositories import get_picturebook_project

        with session_scope(self._database_url) as session:
            project = get_picturebook_project(session, project_id)
            if project is None:
                raise ValueError("绘本项目不存在或已被移除")
            expected_hash = getattr(project, "story_plan_hash", None)
            expected_version = getattr(project, "story_plan_version", None)
            if expected_hash and plan_hash and expected_hash != plan_hash:
                raise ValueError("故事规划已更新，请刷新项目后重新提交任务")
            if expected_version and story_plan_version and expected_version != story_plan_version:
                raise ValueError("故事规划版本已更新，请刷新项目后重新提交任务")
            return {
                "story_template_id": story_template_id or getattr(project, "story_template_id", None),
                "story_plan_version": story_plan_version or expected_version,
                "plan_hash": plan_hash or expected_hash,
            }

    def _run_picturebook_images(
        self,
        task_id: str,
        *,
        project_id: str,
        page_ids: list[str] | None,
        regenerate: bool,
    ) -> None:
        from taletoon.picturebook.image_pipeline import generate_picturebook_images
        from taletoon.picturebook.reporting import write_picturebook_outputs

        with session_scope(self._database_url) as session:
            generation_mode = get_picturebook_generation_mode(session, project_id)
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(
                session, project_id, require_pages=True, require_image_model=True
            )
            ensure_picturebook_quality_gate(session, project_id, stage="images")
            progress(STAGE_ANALYZING, "info", "开始生成绘本图片与英文字幕图", {"project_id": project_id})
            summary = generate_picturebook_images(
                session,
                project_id=project_id,
                page_ids=page_ids,
                regenerate=regenerate,
                progress=progress,
            ).model_dump()
            outputs = write_picturebook_outputs(session, project_id=project_id)
            session.commit()
        summary.update(outputs)
        if int(summary.get("failed") or 0) > 0:
            summary["outcome"] = "partial_success"
            summary["warnings"] = [
                {
                    "error_code": "partial_success",
                    "message": f"仍有 {summary['failed']} 页图片生成失败，可单独重试失败页。",
                    "failed_pages": list(summary.get("failed_pages") or []),
                }
            ]
        self._record_success(task_id, summary, Path(outputs["report_path"]))

    def _run_picturebook_tts(
        self,
        task_id: str,
        *,
        project_id: str,
        page_ids: list[str] | None,
        regenerate: bool,
        voice: str,
        speed: float,
    ) -> None:
        from taletoon.picturebook.reporting import write_picturebook_outputs
        from taletoon.picturebook.tts_client import generate_picturebook_tts

        with session_scope(self._database_url) as session:
            generation_mode = get_picturebook_generation_mode(session, project_id)
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(
                session, project_id, require_pages=True, require_tts_model=True
            )
            progress(STAGE_ANALYZING, "info", "开始生成绘本英文配音", {"project_id": project_id, "voice": voice})
            summary = generate_picturebook_tts(
                session,
                project_id=project_id,
                page_ids=page_ids,
                regenerate=regenerate,
                voice=voice,
                speed=speed,
                progress=progress,
            ).model_dump()
            outputs = write_picturebook_outputs(session, project_id=project_id)
            session.commit()
        summary.update(outputs)
        if int(summary.get("failed") or 0) > 0:
            summary["outcome"] = "partial_success"
            summary["warnings"] = [
                {
                    "error_code": "partial_success",
                    "message": f"仍有 {summary['failed']} 页配音失败，可单独重试失败页。",
                    "failed_pages": list(summary.get("failed_pages") or []),
                }
            ]
        self._record_success(task_id, summary, Path(outputs["report_path"]))

    def _run_picturebook_video(
        self,
        task_id: str,
        *,
        project_id: str,
        subtitle_mode: str,
        bgm_asset_path: str | None,
        voice_volume: float,
        bgm_volume: float,
    ) -> None:
        from taletoon.picturebook.reporting import write_picturebook_outputs
        from taletoon.picturebook.video_composer import compose_picturebook_video

        with session_scope(self._database_url) as session:
            generation_mode = get_picturebook_generation_mode(session, project_id)
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(session, project_id, require_pages=True)
            ensure_picturebook_quality_gate(session, project_id, stage="video")
            progress(STAGE_ANALYZING, "info", "开始合成绘本静态短视频", {"project_id": project_id})
            summary = compose_picturebook_video(
                session,
                project_id=project_id,
                subtitle_mode=subtitle_mode,
                bgm_asset_path=bgm_asset_path,
                voice_volume=voice_volume,
                bgm_volume=bgm_volume,
                progress=progress,
            ).model_dump()
            outputs = write_picturebook_outputs(session, project_id=project_id)
            session.commit()
        summary.update(outputs)
        self._record_success(task_id, summary, Path(outputs["report_path"]))

    def _run_picturebook_full_pipeline(
        self,
        task_id: str,
        *,
        project_id: str,
        regenerate: bool,
        voice: str,
        speed: float,
        subtitle_mode: str,
        bgm_asset_path: str | None,
        voice_volume: float,
        bgm_volume: float,
    ) -> None:
        from taletoon.picturebook.image_pipeline import generate_picturebook_images
        from taletoon.picturebook.reporting import write_picturebook_outputs
        from taletoon.picturebook.tts_client import generate_picturebook_tts
        from taletoon.picturebook.video_composer import compose_picturebook_video

        with session_scope(self._database_url) as session:
            generation_mode = get_picturebook_generation_mode(session, project_id)
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(
                session,
                project_id,
                require_pages=True,
                require_image_model=True,
                require_tts_model=True,
            )
            ensure_picturebook_quality_gate(session, project_id, stage="images")
            progress(STAGE_ANALYZING, "info", "第 1/3 步：生成绘本图片与字幕图", {"project_id": project_id})
            image_summary = generate_picturebook_images(
                session,
                project_id=project_id,
                regenerate=regenerate,
                progress=progress,
            ).model_dump()
            _raise_if_picturebook_stage_failed("图片阶段", image_summary, "配音阶段")
            progress(STAGE_ANALYZING, "info", "第 2/3 步：生成英文配音", {"project_id": project_id})
            tts_summary = generate_picturebook_tts(
                session,
                project_id=project_id,
                regenerate=regenerate,
                voice=voice,
                speed=speed,
                progress=progress,
            ).model_dump()
            _raise_if_picturebook_stage_failed("配音阶段", tts_summary, "视频合成阶段")
            progress(STAGE_ANALYZING, "info", "第 3/3 步：合成静态短视频", {"project_id": project_id})
            video_summary = compose_picturebook_video(
                session,
                project_id=project_id,
                subtitle_mode=subtitle_mode,
                bgm_asset_path=bgm_asset_path,
                voice_volume=voice_volume,
                bgm_volume=bgm_volume,
                progress=progress,
            ).model_dump()
            outputs = write_picturebook_outputs(session, project_id=project_id)
            session.commit()
        summary = {
            "project_id": project_id,
            "images": image_summary,
            "tts": tts_summary,
            "video": video_summary,
            **outputs,
        }
        self._record_success(task_id, summary, Path(outputs["report_path"]))

    def _run_picturebook_episode_pipeline(
        self,
        task_id: str,
        *,
        project_id: str,
        adaptation_id: str,
        episode_no: int,
        production_scope: str = "episode",
        visual_version_id: str | None = None,
        regenerate: bool = False,
        voice: str = "alloy",
        speed: float = 0.85,
        subtitle_mode: str = "bilingual_burned_in",
        bgm_asset_path: str | None = None,
        voice_volume: float = 1.0,
        bgm_volume: float = 0.18,
    ) -> None:
        """Episode-scoped fairy-tale pipeline. Reuses existing image/TTS/ffmpeg services,
        scoped to this episode's page_ids. Fails fast if the episode is no longer
        confirmed/stale (only retries failed frames on partial failure)."""
        from taletoon.picturebook.fairy_tale_production import (
            EpisodeNotConfirmedError,
            episode_is_production_ready,
            page_ids_for_episode,
        )
        from taletoon.picturebook.fairy_tale_reporting import write_fairy_tale_outputs
        from taletoon.picturebook.fairy_tale_repositories import get_adaptation_by_id
        from taletoon.picturebook.image_pipeline import generate_picturebook_images
        from taletoon.picturebook.tts_client import generate_picturebook_tts
        from taletoon.picturebook.video_composer import compose_picturebook_video

        with session_scope(self._database_url) as session:
            generation_mode = get_picturebook_generation_mode(session, project_id)
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode=generation_mode,
                    extra={
                        "adaptation_id": adaptation_id,
                        "episode_no": episode_no,
                        "production_scope": production_scope,
                    },
                ),
            )
            _mark_running(session, task_id)
            if not episode_is_production_ready(
                session, project_id=project_id, adaptation_id=adaptation_id, episode_no=episode_no
            ):
                raise EpisodeNotConfirmedError("剧集未确认或质量未通过，停止生产")
            page_ids = page_ids_for_episode(session, project_id=project_id, episode_no=episode_no)
            if not page_ids:
                raise EpisodeNotConfirmedError("剧集没有可生产的页面，请先映射分镜")
            adaptation = get_adaptation_by_id(session, adaptation_id)
            if adaptation is None:
                raise EpisodeNotConfirmedError("改编版本不存在，停止生产")
            output_relative_dir = f"v{adaptation.version}/ep{episode_no}"
            picturebook_support._validate_picturebook_project_ready(
                session,
                project_id,
                require_pages=True,
                require_image_model=True,
                require_tts_model=True,
            )
            progress(
                STAGE_ANALYZING,
                "info",
                f"第 1/3 步：生成第 {episode_no} 集图片与字幕图",
                {"episode_no": episode_no, "page_ids": page_ids},
            )
            image_summary = generate_picturebook_images(
                session,
                project_id=project_id,
                page_ids=page_ids,
                regenerate=regenerate,
                progress=progress,
                output_relative_dir=output_relative_dir,
            ).model_dump()
            _raise_if_picturebook_stage_failed(f"第 {episode_no} 集图片阶段", image_summary, "配音阶段")
            progress(STAGE_ANALYZING, "info", f"第 2/3 步：生成第 {episode_no} 集配音", {"episode_no": episode_no})
            tts_summary = generate_picturebook_tts(
                session,
                project_id=project_id,
                page_ids=page_ids,
                regenerate=regenerate,
                voice=voice,
                speed=speed,
                progress=progress,
                output_relative_dir=output_relative_dir,
            ).model_dump()
            _raise_if_picturebook_stage_failed(f"第 {episode_no} 集配音阶段", tts_summary, "视频合成阶段")
            progress(STAGE_ANALYZING, "info", f"第 3/3 步：合成第 {episode_no} 集短视频", {"episode_no": episode_no})
            video_summary = compose_picturebook_video(
                session,
                project_id=project_id,
                page_ids=page_ids,
                subtitle_mode=subtitle_mode,
                bgm_asset_path=bgm_asset_path,
                voice_volume=voice_volume,
                bgm_volume=bgm_volume,
                progress=progress,
                output_relative_dir=output_relative_dir,
            ).model_dump()
            outputs = write_fairy_tale_outputs(session, project_id=project_id, adaptation_id=adaptation_id)
            outputs["report_path"] = outputs["episode_report_paths"][episode_no]
            session.commit()
        summary = {
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "episode_no": episode_no,
            "production_scope": production_scope,
            "images": image_summary,
            "tts": tts_summary,
            "video": video_summary,
            **outputs,
        }
        self._record_success(task_id, summary, Path(outputs["report_path"]))
