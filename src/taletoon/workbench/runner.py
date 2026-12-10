"""WorkbenchTaskRunner: turns a homepage submit into an observable background task.

Submit creates a task row + initial event, spawns a daemon thread that runs
the orchestrator with a progress callback (writing events + stage transitions
and committing so pollers see progress), and returns the task id immediately.
Single-active-task guard: a second submit while a task is still in flight
reattaches to the existing task instead of spawning a duplicate worker.
"""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import inspect
import json
from pathlib import Path
import re
import threading
import time
import traceback
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy import update as sqlalchemy_update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from taletoon.config import Settings
from taletoon.db.models import ModelSetting, PicturebookProject, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    DEFAULT_WORKBENCH_EVENT_LIMIT,
    STALE_AFTER_SECONDS,
    append_workbench_task_event,
    clear_workbench_task_cancel_request,
    clear_workbench_task_error,
    create_workbench_task,
    fail_stale_running_tasks,
    list_workbench_task_events,
    resolve_workbench_task_hierarchy,
    update_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    PicturebookQualityGateError,
    build_picturebook_event_details,
    ensure_picturebook_quality_gate,
    get_picturebook_generation_mode,
    merge_picturebook_event_details,
)
from taletoon.picturebook.video_composer import PicturebookVideoError
from taletoon.workbench.types import ProgressCallback


def _serialize_character_entries(entries: list[Any]) -> list[dict[str, Any]]:
    """Normalize persisted JSON characters and in-memory models for visual setup."""
    normalized: list[dict[str, Any]] = []
    for entry in entries:
        if isinstance(entry, dict):
            normalized.append(dict(entry))
        elif hasattr(entry, "model_dump"):
            normalized.append(entry.model_dump())
        else:
            raise TypeError(f"角色设定数据类型不受支持: {type(entry).__name__}")
    return normalized


def _select_approved_visual_version(
    session: Session,
    *,
    project_id: str,
    adaptation_id: str,
    locked_visual_version_id: str | None,
):
    """Resolve the visual contract without assuming historical uniqueness.

    Automatic production must honor the version captured in its task snapshot.
    Legacy projects may contain multiple approved versions, so an unbound task
    falls back deterministically to the newest approved version.
    """
    from taletoon.db.models import FairyTaleVisualVersion

    query = session.query(FairyTaleVisualVersion).filter_by(
        project_id=project_id,
        adaptation_id=adaptation_id,
        status="approved",
    )
    if locked_visual_version_id:
        visual = query.filter_by(visual_version_id=locked_visual_version_id).one_or_none()
        if visual is None:
            raise ValueError("自动生产锁定的视觉版本不存在或未审核")
        return visual
    return query.order_by(FairyTaleVisualVersion.version_no.desc(), FairyTaleVisualVersion.id.desc()).first()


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


def _require_producible_story_plan(plan: Any) -> None:
    """Prevent failed or empty plans from becoming confirmed adaptations."""
    from taletoon.picturebook.fairy_tale_service import FairyTalePlanningError

    error = getattr(plan, "error", None)
    if error is not None:
        code = str(getattr(error, "code", "storyboard_schema_invalid") or "storyboard_schema_invalid")
        message = str(getattr(error, "message", "自动分集响应无效") or "自动分集响应无效")
        raise FairyTalePlanningError(
            f"{code}: {message}",
            code=code,
            remediation=str(
                getattr(error, "remediation", "请修正或重试分集与分镜模型输出") or "请修正或重试分集与分镜模型输出"
            ),
            status=str(getattr(plan, "status", "storyboard_revision_required") or "storyboard_revision_required"),
        )
    if not getattr(plan, "episodes", None):
        raise FairyTalePlanningError(
            "storyboard_schema_invalid: 自动分集响应未包含剧集",
            code="storyboard_schema_invalid",
            remediation="修正或重试分集与分镜模型输出，然后重新生成分镜。",
            status="storyboard_revision_required",
        )


# Stages normalized across both task types (spec §18.2).
STAGE_VALIDATING = "validating"
STAGE_COLLECTING = "collecting"
STAGE_NORMALIZING = "normalizing"
STAGE_ANALYZING = "analyzing"
STAGE_WRITING_REPORT = "writing_report"
STAGE_COMPLETED = "completed"
PRODUCTION_STALE_SWEEP_EXCLUSIONS = ("picturebook_production_job",)
_AUTOMATIC_SUBMISSION_LOCK = threading.Lock()


def _automatic_task_is_owned(task_type: str | None, payload: Mapping[str, Any] | None) -> bool:
    """Own only tasks with the canonical JSON boolean ``autonomous: true``."""
    payload = payload or {}
    return str(task_type or "") == "fairy_tale_automatic_production" and payload.get("autonomous") is True


_AUTOMATIC_SUBMISSION_STAGES = {
    "project_setup",
    "planning",
    "visual_setup",
    "character_preparation",
    "storyboard",
    "production",
    "completed",
}


def _automatic_submission_stage_is_allowed(stage: str | None) -> bool:
    """Allow the worker to own planning, while rejecting unknown/stale gates."""
    return str(stage or "").strip() in _AUTOMATIC_SUBMISSION_STAGES


class WorkbenchTaskRunner:
    """Spawns and observes background workbench tasks.

    A single shared instance is used by the API layer; the in-process worker
    threads it spawns are daemons, so they never block process exit.
    """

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

    def _register_default_production_node_handlers(self) -> None:
        self.register_production_node_handlers(
            {
                "story_plan": self._handle_confirmed_story_plan_node,
                "validating": self._handle_automatic_validating_node,
                "planning_story": self._handle_confirmed_story_plan_node,
                "planning_storyboard": self._handle_automatic_storyboard_planning_node,
                "planning_comic_pages": self._handle_automatic_comic_page_planning_node,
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

    # ------------------------------------------------------------------ submit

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

    def submit_series_chapter_production(
        self,
        *,
        series_id: str,
        chapter_key: str,
    ) -> dict:
        from taletoon.picturebook.series_production import get_chapter_continue_target

        with session_scope(self._database_url) as session:
            target = get_chapter_continue_target(
                session,
                series_id=series_id,
                chapter_key=chapter_key,
            )
            generation_mode = get_picturebook_generation_mode(session, target.project_id)
            if generation_mode != "fairy_tale_comic_v2":
                raise ValueError("系列章节生产仅支持童话漫画短片项目")
            variant_id = self._resolve_series_chapter_variant(
                session,
                project_id=target.project_id,
                series_id=series_id,
                chapter_key=chapter_key,
                chapter_run_id=target.run_id,
                adaptation_id=target.adaptation_id,
                episode_id=target.episode_id,
                episode_no=target.episode_no,
                visual_version_id=target.visual_version_id,
            )
            identity = {
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
                "adaptation_id": target.adaptation_id,
                "episode_id": target.episode_id,
                "episode_no": target.episode_no,
                "visual_version_id": target.visual_version_id,
                "production_scope": "episode",
                "target_boundary": {
                    "series_id": series_id,
                    "chapter_key": chapter_key,
                    "chapter_run_id": target.run_id,
                    "episode_id": target.episode_id,
                    "visual_version_id": target.visual_version_id,
                },
                "series_chapter": True,
            }

        return self._submit(
            task_type="picturebook_production_job",
            input_payload={
                "project_id": target.project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "variant_id": variant_id,
                **identity,
            },
            input_summary={
                "project_id": target.project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
            },
            worker=self._run_picturebook_production_job,
            worker_kwargs={
                "project_id": target.project_id,
                "variant_id": variant_id,
                "episode_no": target.episode_no,
                "production_stage": None,
            },
            kickoff_message=f"任务已创建，等待续制章节 {chapter_key}",
            kickoff_details=build_picturebook_event_details(
                project_id=target.project_id,
                generation_mode=generation_mode,
                extra=identity,
            ),
        )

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
        from taletoon.picturebook.fairy_tale_automation import dump_automation_task_snapshot

        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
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
        return task | {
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

    def submit_picturebook_production_job(
        self,
        project_id: str,
        variant_id: str,
        episode_no: int | None = None,
        production_stage: str | None = None,
    ) -> dict:
        from taletoon.picturebook.production_repositories import get_delivery_variant

        with session_scope(self._database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            variant = get_delivery_variant(session, variant_id)
            if variant is None or variant.project_id != project_id:
                raise ValueError("交付版本不存在或不属于该项目")
            generation_mode = get_picturebook_generation_mode(session, project_id)

        production_scope = "full_story" if episode_no is None else "episode"
        if production_stage not in {None, "tts", "compose"}:
            raise ValueError("不支持的童话漫画生产阶段")
        return self._submit(
            task_type="picturebook_production_job",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "variant_id": variant_id,
                "episode_no": episode_no,
                "production_scope": production_scope,
                "production_stage": production_stage,
            },
            input_summary={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "episode_no": episode_no,
                "production_stage": production_stage,
                "production_scope": production_scope,
            },
            worker=self._run_picturebook_production_job,
            worker_kwargs={
                "project_id": project_id,
                "variant_id": variant_id,
                "episode_no": episode_no,
                "production_stage": production_stage,
            },
            kickoff_message="任务已创建，等待执行童话漫画自动生产任务",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode=generation_mode,
                extra={
                    "delivery_variant_id": variant_id,
                    "episode_no": episode_no,
                    "production_scope": production_scope,
                },
            ),
        )

    def submit_fairy_tale_packaging_job(
        self,
        *,
        project_id: str,
        english_source_variant_id: str,
        chinese_source_variant_id: str,
    ) -> dict:
        """Create a new bilingual delivery that wraps verified body MP4/SRT files."""
        from taletoon.picturebook.production_repositories import (
            create_delivery_variant,
            get_delivery_variant,
        )

        task_id = uuid.uuid4().hex
        with session_scope(self._database_url) as session:
            english_source = get_delivery_variant(session, english_source_variant_id)
            chinese_source = get_delivery_variant(session, chinese_source_variant_id)
            if (
                english_source is None
                or chinese_source is None
                or english_source.project_id != project_id
                or chinese_source.project_id != project_id
                or english_source.language != "en"
                or chinese_source.language != "zh"
            ):
                raise ValueError("包装任务需要同一项目中已完成的英文和中文交付版本")
            source_paths = {
                "en": self._verified_body_delivery_paths(session, english_source),
                "zh": self._verified_body_delivery_paths(session, chinese_source),
            }
            english = create_delivery_variant(
                session,
                project_id,
                english_source.delivery_variant_id,
                "en",
                english_source.production_config_snapshot_json,
            )
            chinese = create_delivery_variant(
                session,
                project_id,
                english.delivery_variant_id,
                "zh",
                chinese_source.production_config_snapshot_json,
            )
            english_bilingual_config = dict(english_source.production_config_snapshot_json or {})
            english_bilingual_config["subtitle"] = {"mode": "en_only"}
            english_bilingual = create_delivery_variant(
                session,
                project_id,
                english.delivery_variant_id,
                "en",
                english_bilingual_config,
            )
            english.asset_reuse_policy_json = {
                "packaging_only": True,
                "source_variant_id": english_source.delivery_variant_id,
                "body_media": source_paths["en"],
                "intro_language": "en",
                "outro_language": "en",
                "subtitle_mode": "en_only",
            }
            chinese.asset_reuse_policy_json = {
                "packaging_only": True,
                "source_variant_id": chinese_source.delivery_variant_id,
                "body_media": source_paths["zh"],
            }
            english_bilingual.asset_reuse_policy_json = {
                "packaging_only": True,
                "source_variant_id": english_source.delivery_variant_id,
                "body_media": source_paths["en"],
                "intro_language": "zh",
                "outro_language": "zh",
                "subtitle_mode": "bilingual",
            }
            payload = {
                "project_id": project_id,
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_ids": {
                    "en": english.delivery_variant_id,
                    "zh": chinese.delivery_variant_id,
                    "en_bilingual": english_bilingual.delivery_variant_id,
                },
                "delivery_variant_id": english.delivery_variant_id,
                "variant_id": english.delivery_variant_id,
                "packaging_only": True,
                "source_delivery_variant_ids": {
                    "en": english_source.delivery_variant_id,
                    "zh": chinese_source.delivery_variant_id,
                },
            }
            create_workbench_task(
                session,
                task_id=task_id,
                task_type="picturebook_production_job",
                input_payload=payload,
                input_summary={
                    "project_id": project_id,
                    "delivery_variant_ids": payload["delivery_variant_ids"],
                    "packaging_only": True,
                },
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message="任务已创建，复用既有正文并生成封面与频道片头",
                details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={"delivery_variant_ids": payload["delivery_variant_ids"], "packaging_only": True},
                ),
            )
        self._start_picturebook_production_thread(task_id)
        return self.get_task(task_id) or {"task_id": task_id}

    def submit_fairy_tale_page_turn_recompose_job(
        self,
        *,
        project_id: str,
        source_english_variant_id: str,
        page_turn: dict[str, Any],
        source_chinese_variant_id: str | None = None,
    ) -> dict:
        """Queue a fresh bilingual delivery that only recomposes final media."""
        from taletoon.picturebook.production_repositories import (
            create_page_turn_recompose_bilingual_delivery_variants,
        )

        task_id = uuid.uuid4().hex
        with session_scope(self._database_url) as session:
            english, chinese = create_page_turn_recompose_bilingual_delivery_variants(
                session,
                source_english_variant_id=source_english_variant_id,
                source_chinese_variant_id=source_chinese_variant_id,
                page_turn=page_turn,
            )
            if english.project_id != project_id:
                raise ValueError("来源交付版本不属于该项目")
            payload = {
                "project_id": project_id,
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_ids": {
                    "en": english.delivery_variant_id,
                    "zh": chinese.delivery_variant_id,
                },
                "delivery_variant_id": english.delivery_variant_id,
                "variant_id": english.delivery_variant_id,
                "recompose_only": True,
                "source_delivery_variant_ids": {
                    "en": source_english_variant_id,
                    "zh": str((chinese.asset_reuse_policy_json or {}).get("source_variant_id") or ""),
                },
            }
            create_workbench_task(
                session,
                task_id=task_id,
                task_type="fairy_tale_recompose",
                input_payload=payload,
                input_summary={
                    "project_id": project_id,
                    "delivery_variant_ids": payload["delivery_variant_ids"],
                    "recompose_only": True,
                },
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message="任务已创建，复用既有图片、旁白、字幕和频道片头重新合成翻页视频",
                details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={"delivery_variant_ids": payload["delivery_variant_ids"], "recompose_only": True},
                ),
            )
        self._start_picturebook_production_thread(task_id)
        return self.get_task(task_id) or {"task_id": task_id}

    @staticmethod
    def _verified_body_delivery_paths(session: Any, variant: Any) -> dict[str, dict[str, str]]:
        from taletoon.db.models import PicturebookAsset

        episodes = dict((variant.output_manifest_json or {}).get("episodes") or {})
        chapter_run_id = str((variant.asset_reuse_policy_json or {}).get("chapter_run_id") or "").strip()
        paths: dict[str, dict[str, str]] = {}
        for episode_no, episode in episodes.items():
            if chapter_run_id and str((episode or {}).get("chapter_run_id") or "") != chapter_run_id:
                continue
            nodes = dict((episode or {}).get("nodes") or {})
            video = next((entry for entry in nodes.values() if (entry or {}).get("node_type") == "video_compose"), {})
            subtitle = next(
                (entry for entry in nodes.values() if (entry or {}).get("node_type") == "subtitle_timeline"), {}
            )
            video_output = dict((video or {}).get("output_paths") or {})
            video_path = str(video_output.get("video") or "")
            body_video_path = ""
            for asset_id in video.get("artifact_ids") or []:
                asset = (
                    session.query(PicturebookAsset)
                    .filter_by(asset_id=asset_id, project_id=variant.project_id)
                    .one_or_none()
                )
                metadata = dict((asset.asset_metadata if asset is not None else {}) or {})
                candidate = str(metadata.get("body_video_path") or "")
                if candidate and Path(candidate).is_file():
                    body_video_path = candidate
                    break
            if not body_video_path and video_path:
                candidate = Path(video_path)
                if candidate.name in {"final-with-intro.mp4", "final-burned.mp4"}:
                    pure_body = candidate.with_name("final.mp4")
                    if pure_body.is_file():
                        body_video_path = str(pure_body)
            if body_video_path:
                video_path = body_video_path
            subtitle_path = str(dict((subtitle or {}).get("output_paths") or {}).get("subtitle") or "")
            if not Path(video_path).is_file() or not Path(subtitle_path).is_file():
                raise ValueError(f"第 {episode_no} 集正文 MP4 或 SRT 不可用，不能创建包装制作")
            paths[str(episode_no)] = {
                "video": video_path,
                "subtitle": subtitle_path,
                "source_intro_duration_ms": str(
                    next(
                        (
                            (asset.asset_metadata or {}).get("intro_duration_ms")
                            for asset_id in video.get("artifact_ids") or []
                            for asset in [
                                session.query(PicturebookAsset)
                                .filter_by(asset_id=asset_id, project_id=variant.project_id)
                                .one_or_none()
                            ]
                            if asset is not None and (asset.asset_metadata or {}).get("body_video_path")
                        ),
                        0,
                    )
                ),
            }
        if not paths:
            raise ValueError("来源交付没有可复用的正文 MP4/SRT")
        return paths

    def submit_fairy_tale_autonomous_job(
        self,
        project_id: str,
        source_id: str,
        settings: Any,
        *,
        idempotency_key: str | None = None,
        new_production_version: bool = False,
        target_page_numbers: list[int] | None = None,
    ) -> dict:
        """Submit one idempotent bilingual production graph with frozen settings."""
        from taletoon.picturebook.production_models import FairyTaleCreativeSettings
        from taletoon.picturebook.production_repositories import (
            assert_autonomous_submission_identity,
            create_new_bilingual_delivery_variants,
            create_or_reuse_bilingual_delivery_variants,
            find_autonomous_production_task,
            get_autonomous_production_submission,
            reserve_autonomous_production_submission,
        )

        if not isinstance(settings, FairyTaleCreativeSettings):
            raise TypeError("settings must be FairyTaleCreativeSettings")
        canonical_key = idempotency_key or (f"fairy-tale-autonomous:{project_id}:{source_id}:{settings.config_hash}")
        task_id = uuid.uuid4().hex
        with session_scope(self._database_url) as session:
            submission = get_autonomous_production_submission(
                session,
                idempotency_key=canonical_key,
            )
            if submission is not None:
                assert_autonomous_submission_identity(
                    submission,
                    source_id=source_id,
                    settings_snapshot_hash=settings.config_hash,
                )
            existing = find_autonomous_production_task(
                session,
                idempotency_key=canonical_key,
            )
            if existing is not None:
                return _serialize_with_events(session, existing) | {
                    "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                    "settings_snapshot_hash": str((existing.input_payload or {}).get("settings_snapshot_hash") or ""),
                }
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            project_source_id = str((project.story_brief or {}).get("source_id") or project.story_library_id or "")
            if project_source_id and project_source_id != source_id:
                raise ValueError("选择的童话来源与项目不一致")
            if get_picturebook_generation_mode(session, project_id) != "fairy_tale_comic_v2":
                raise ValueError("项目不是童话漫画短片")
            submission, is_owner = reserve_autonomous_production_submission(
                session,
                idempotency_key=canonical_key,
                task_id=task_id,
                project_id=project_id,
                source_id=source_id,
                settings_snapshot_hash=settings.config_hash,
            )
            if not is_owner:
                existing = _get_task(session, submission.task_id)
                if existing is None:
                    # The winner reserves the key before inserting the task. Give
                    # that transaction a short handoff window before declaring the
                    # submission unavailable.
                    import time

                    session.rollback()
                    for _ in range(50):
                        time.sleep(0.01)
                        with session_scope(self._database_url) as retry_session:
                            existing = _get_task(retry_session, submission.task_id)
                            if existing is not None:
                                return _serialize_with_events(retry_session, existing) | {
                                    "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                                    "settings_snapshot_hash": str(
                                        (existing.input_payload or {}).get("settings_snapshot_hash") or ""
                                    ),
                                }
                if existing is not None:
                    return _serialize_with_events(session, existing) | {
                        "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                        "settings_snapshot_hash": str(
                            (existing.input_payload or {}).get("settings_snapshot_hash") or ""
                        ),
                    }
                raise RuntimeError("自动生产任务正在初始化，请使用同一幂等键重试")
            if new_production_version and idempotency_key is None:
                raise ValueError("新制作版本必须提供唯一 idempotency_key")
            variant_factory = (
                create_new_bilingual_delivery_variants
                if new_production_version
                else create_or_reuse_bilingual_delivery_variants
            )
            english, chinese = variant_factory(
                session,
                project_id=project_id,
                settings=settings,
            )
            payload = {
                "project_id": project_id,
                "source_id": source_id,
                "generation_mode": "fairy_tale_comic_v2",
                "autonomous_idempotency_key": canonical_key,
                "settings_snapshot": settings.model_dump(mode="json"),
                "settings_snapshot_hash": settings.config_hash,
                "delivery_variant_ids": {
                    "en": english.delivery_variant_id,
                    "zh": chinese.delivery_variant_id,
                },
                # Existing readers continue to resolve the English branch.
                "delivery_variant_id": english.delivery_variant_id,
                "variant_id": english.delivery_variant_id,
                "production_scope": "full_story",
                "target_page_numbers": [int(page_no) for page_no in target_page_numbers or []],
                "new_production_version": new_production_version,
                "autonomous": True,
            }
            create_workbench_task(
                session,
                task_id=task_id,
                task_type="picturebook_production_job",
                input_payload=payload,
                input_summary={
                    "project_id": project_id,
                    "source_id": source_id,
                    "settings_snapshot_hash": settings.config_hash,
                    "delivery_variant_ids": payload["delivery_variant_ids"],
                    "autonomous": True,
                },
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message="任务已创建，等待执行双语童话漫画自动生产",
                details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={
                        "settings_snapshot_hash": settings.config_hash,
                        "delivery_variant_ids": payload["delivery_variant_ids"],
                    },
                ),
            )

        self._start_picturebook_production_thread(task_id)
        task = self.get_task(task_id) or {
            "task_id": task_id,
        }
        return task | {
            "project_id": project_id,
            "settings_snapshot_hash": settings.config_hash,
        }

    def run_production_job(
        self,
        task_id: str,
        job_id: str,
        resume_retryable: bool = False,
    ) -> None:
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
                self._record_production_job_terminal_state(task_id, succeeded=False)
                return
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

        # SQLite permits only one writer at a time. A separate image pool and
        # TTS pool can still overlap writes even with WAL and busy_timeout, and
        # a failed node may then fail again while recording its failure state.
        # Keep provider calls outside transactions, but serialize the complete
        # node execution batch for the local SQLite runtime.
        if self._database_url.startswith("sqlite"):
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
                max_workers=snapshot.concurrency.image,
                thread_name_prefix=f"production-image-{job_id[:8]}",
            ) as image_pool,
            ThreadPoolExecutor(
                max_workers=snapshot.concurrency.tts,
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
            completion_event = self._completion_events.setdefault(task_id, threading.Event())
        thread = threading.Thread(
            target=self._worker_main,
            name=f"workbench-picturebook-production-{task_id[:8]}",
            args=(
                task_id,
                "picturebook_production_job",
                self.run_production_job,
                {"job_id": task_id, "resume_retryable": include_retryable},
                completion_event,
            ),
            daemon=True,
        )
        thread.start()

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

    # ------------------------------------------------------------------ worker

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

    def _handle_automatic_localize_and_deliver_node(self, **context: Any) -> dict[str, Any]:
        """Build Chinese delivery from completed English assets through existing services."""
        from taletoon.db.models import FairyTaleComicPage, PicturebookDeliveryVariant, PicturebookLocalizedSegment
        from taletoon.picturebook.image_pipeline import generate_fairy_tale_page_image_node
        from taletoon.picturebook.production_models import normalize_delivery_config
        from taletoon.picturebook.production_repositories import (
            create_delivery_variant,
            ensure_chinese_localized_segments,
        )
        from taletoon.picturebook.tts_client import generate_fairy_tale_tts_segment_node
        from taletoon.picturebook.video_composer import (
            build_fairy_tale_subtitle_timeline_node,
            compose_fairy_tale_video_node,
        )

        english_id = str(context.get("delivery_variant_id") or "")
        episode_id = str(context.get("episode_id") or "").strip()
        if not english_id:
            raise ValueError("英文交付版本缺失，不能创建中文交付")
        if not episode_id:
            raise ValueError("中文交付缺少锁定的 episode_id，不能继续本地化生产")
        with session_scope(self._database_url) as session:
            english = (
                session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=english_id, language="en").one()
            )
            chinese = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(project_id=english.project_id, base_variant_id=english_id, language="zh")
                .order_by(PicturebookDeliveryVariant.id.desc())
                .first()
            )
            if chinese is None:
                chinese = create_delivery_variant(
                    session,
                    english.project_id,
                    english_id,
                    "zh",
                    normalize_delivery_config("zh", {}),
                    asset_reuse_policy={"reuse_visual_assets": True, "regenerate_images": False},
                )
            ensure_chinese_localized_segments(
                session, english_variant_id=english_id, chinese_variant_id=chinese.delivery_variant_id
            )
            pages = (
                session.query(FairyTaleComicPage)
                .filter_by(
                    visual_version_id=str(context.get("visual_version_id") or ""),
                    episode_id=episode_id,
                    status="confirmed",
                )
                .all()
            )
            page_ids = [page.comic_page_id for page in pages]
            localized_query = session.query(PicturebookLocalizedSegment).filter_by(
                delivery_variant_id=chinese.delivery_variant_id
            )
            if page_ids:
                localized_query = localized_query.filter(PicturebookLocalizedSegment.page_id.in_(page_ids))
            localized = localized_query.order_by(PicturebookLocalizedSegment.sequence_no).all()
            if not pages or not localized:
                raise ValueError("中文交付缺少可复用漫画页或本地化片段")
            config = self._load_delivery_variant_snapshot(session, chinese.delivery_variant_id)
            project_id = english.project_id
            chinese_id = chinese.delivery_variant_id
            segment_ids = [segment.segment_id for segment in localized]
            episode_ids = sorted({str(page.episode_id) for page in pages})

        for page_id in page_ids:
            with session_scope(self._database_url) as session:
                generate_fairy_tale_page_image_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    comic_page_id=page_id,
                    config_snapshot=config,
                    output_relative_dir=f"variants/{chinese_id}",
                    idempotency_key=f"{context['node_id']}:image:{page_id}",
                    provider=self._automatic_provider_seams.image_provider,
                    character_reviewer=self._automatic_provider_seams.character_reviewer,
                )
        for segment_id in segment_ids:
            with session_scope(self._database_url) as session:
                generate_fairy_tale_tts_segment_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    segment_id=segment_id,
                    config_snapshot=config,
                    output_relative_dir=f"variants/{chinese_id}",
                    idempotency_key=f"{context['node_id']}:tts:{segment_id}",
                    provider=self._automatic_provider_seams.tts_provider,
                )
        episodes = []
        for episode_id in episode_ids:
            with session_scope(self._database_url) as session:
                relative_dir = f"variants/{chinese_id}/{episode_id}"
                build_fairy_tale_subtitle_timeline_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    episode_id=episode_id,
                    config_snapshot=config,
                    output_relative_dir=relative_dir,
                    idempotency_key=f"{context['node_id']}:subtitle:{episode_id}",
                )
                episodes.append(
                    compose_fairy_tale_video_node(
                        session,
                        project_id=project_id,
                        delivery_variant_id=chinese_id,
                        episode_id=episode_id,
                        config_snapshot=config,
                        output_relative_dir=relative_dir,
                        idempotency_key=f"{context['node_id']}:video:{episode_id}",
                        ffmpeg_runner=self._automatic_provider_seams.ffmpeg_runner,
                    )
                )
        return {
            "delivery_variant_id": chinese_id,
            "language": "zh",
            "reused_image_assets": True,
            "episodes": episodes,
            "artifact_ids": [],
        }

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

    def _is_autonomous_production_task(self, task_id: str) -> bool:
        with session_scope(self._database_url) as session:
            task = _get_task(session, task_id)
            return bool(task is not None and (task.input_payload or {}).get("autonomous"))

    def _handle_localization_script_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleComicPage, PicturebookLocalizedSegment
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report

        episode_id = self._episode_id_from_node_context(context["node_type"], str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("localization_script 节点缺少 episode_id，无法检查本地化脚本。")
        with session_scope(self._database_url) as session:
            page_ids = [
                page_id
                for (page_id,) in session.query(FairyTaleComicPage.comic_page_id)
                .filter(FairyTaleComicPage.episode_id == episode_id)
                .all()
            ]
            localized_count = (
                session.query(PicturebookLocalizedSegment)
                .filter(PicturebookLocalizedSegment.delivery_variant_id == str(context["delivery_variant_id"]))
                .filter(PicturebookLocalizedSegment.page_id.in_(page_ids))
                .count()
                if page_ids
                else 0
            )
            if localized_count <= 0:
                raise RuntimeError("当前交付版本缺少本地化脚本片段，请先生成 localized segments 后再恢复任务。")
            episode_no = self._require_episode_no(session, episode_id)
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
                artifact_ids=[],
                reused_asset_ids=[],
                output_paths={},
            )
        return {"status": report["status"], "artifact_ids": [], "report": report}

    def _handle_comic_page_image_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleComicPage, PicturebookProductionNode
        from taletoon.picturebook.image_pipeline import generate_fairy_tale_page_image_node

        page_id = self._third_node_key_part(str(context["node_key"]))
        if not page_id:
            raise RuntimeError("comic_page_image 节点缺少 comic_page_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            image_setting = session.scalar(select(ModelSetting).where(ModelSetting.model_type == "image"))
            append_workbench_task_event(
                session,
                str(context["job_id"]),
                level="info",
                stage="comic_page_image",
                message="已提交图片模型请求",
                details=_task_event_details(
                    session,
                    str(context["job_id"]),
                    {
                        "node_key": str(context["node_key"]),
                        "node_type": "comic_page_image",
                        "request_mode": "image_text_with_text_fallback",
                        "provider": getattr(image_setting, "provider", None),
                        "model": getattr(image_setting, "model_name", None),
                        "base_url": getattr(image_setting, "base_url", None),
                    },
                ),
            )
            session.commit()
            return generate_fairy_tale_page_image_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                comic_page_id=page_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                force_regenerate=(
                    int(session.query(FairyTaleComicPage).filter_by(comic_page_id=page_id).one().page_no)
                    in set(context.get("target_page_numbers") or ())
                ),
                enforce_character_review=True,
                provider=self._automatic_provider_seams.image_provider,
                character_reviewer=self._automatic_provider_seams.character_reviewer,
            )

    def _handle_tts_segment_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.tts_client import generate_fairy_tale_tts_segment_node

        segment_id = self._third_node_key_part(str(context["node_key"]))
        if not segment_id:
            raise RuntimeError("tts_segment 节点缺少 segment_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            return generate_fairy_tale_tts_segment_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                segment_id=segment_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                provider=self._automatic_provider_seams.tts_provider,
            )

    def _handle_cover_generation_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleVisualVersion, PicturebookProductionNode
        from taletoon.picturebook.fairy_tale_cover_service import generate_fairy_tale_covers
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("cover_generation 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            visual_query = session.query(FairyTaleVisualVersion).filter_by(
                project_id=str(context["project_id"]),
                status="approved",
            )
            if context.get("visual_version_id"):
                visual_query = visual_query.filter_by(
                    visual_version_id=str(context["visual_version_id"]),
                )
            visual = visual_query.order_by(FairyTaleVisualVersion.id.desc()).first()
            if node is None or visual is None:
                raise ValueError("封面节点缺少生产节点或已审核视觉版本")
            result = generate_fairy_tale_covers(
                session,
                project_id=str(context["project_id"]),
                visual_version_id=visual.visual_version_id,
                episode_id=episode_id,
                chapter_key=str(context.get("chapter_key") or "") or None,
                chapter_run_id=str(context.get("chapter_run_id") or "") or None,
            )
            episode_no = self._require_episode_no(session, episode_id)
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type="cover_generation",
                node_key=str(context["node_key"]),
                artifact_ids=[result.landscape_asset_id, result.portrait_asset_id],
                output_paths={},
                errors=[],
            )
            return {
                "status": report["status"],
                "artifact_ids": [result.landscape_asset_id, result.portrait_asset_id],
                "reused_asset_ids": [],
                "output_paths": {},
                "report": report,
            }

    def _handle_channel_intro_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import (
            FairyTaleSourceRecord,
            FairyTaleVisualVersion,
            PicturebookAsset,
            PicturebookDeliveryVariant,
            PicturebookProductionNode,
            PicturebookProject,
            StoryAdaptationRecord,
        )
        from taletoon.picturebook.fairy_tale_intro_package import (
            build_channel_intro_text,
            build_channel_outro_text,
            latest_channel_intro_package,
            latest_channel_outro_package,
            persist_channel_intro_audio,
            persist_channel_outro_audio,
        )
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
        from taletoon.picturebook.tts_client import (
            _default_tts_provider,
            _invoke_tts_provider,
            fairy_tale_narration_prompt,
        )

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("channel_intro 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            visual_query = session.query(FairyTaleVisualVersion).filter_by(
                project_id=str(context["project_id"]),
                status="approved",
            )
            if context.get("visual_version_id"):
                visual_query = visual_query.filter_by(
                    visual_version_id=str(context["visual_version_id"]),
                )
            visual = visual_query.order_by(FairyTaleVisualVersion.id.desc()).first()
            if node is None or visual is None:
                raise ValueError("片头节点缺少生产节点或已审核视觉版本")
            project = session.query(PicturebookProject).filter_by(project_id=str(context["project_id"])).one_or_none()
            if project is None:
                raise ValueError("片头节点缺少故事项目")
            adaptation_query = session.query(StoryAdaptationRecord).filter_by(
                project_id=str(context["project_id"]),
            )
            if context.get("adaptation_id"):
                adaptation_query = adaptation_query.filter_by(
                    adaptation_id=str(context["adaptation_id"]),
                )
            else:
                adaptation_query = adaptation_query.filter_by(is_current=True)
            adaptation = adaptation_query.order_by(StoryAdaptationRecord.id.desc()).first()
            source = (
                session.query(FairyTaleSourceRecord)
                .filter_by(
                    source_id=str(adaptation.source_id or "") if adaptation is not None else "",
                )
                .one_or_none()
            )
            story_title_zh = str(
                (source.title_zh if source is not None else "")
                or (project.story_brief or {}).get("source_title_zh")
                or project.title
            ).replace("童话漫画-", "", 1)
            story_title_en = str(
                (source.title_en if source is not None else "")
                or (project.story_brief or {}).get("source_title_en")
                or story_title_zh
            )
            story_summary = str(
                (adaptation.full_synopsis if adaptation is not None else "")
                or (source.adaptation_policy if source is not None else "")
                or (project.story_brief or {}).get("summary")
                or ""
            ).strip()
            variants = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(
                    project_id=str(context["project_id"]),
                )
                .order_by(PicturebookDeliveryVariant.id.desc())
                .all()
            )
            by_language: dict[str, PicturebookDeliveryVariant] = {}
            for item in variants:
                by_language.setdefault(str(item.language), item)
            cover = next(
                (
                    asset
                    for asset in session.query(PicturebookAsset)
                    .filter_by(project_id=str(context["project_id"]))
                    .order_by(PicturebookAsset.id.desc())
                    .all()
                    if (asset.asset_metadata or {}).get("cover_kind") == "landscape_opening"
                ),
                None,
            )
            if cover is None:
                raise ValueError("横版封面资产缺失，不能生成频道片头")
            packages = {}
            outro_packages = {}
            reused: list[str] = []
            for language, title, subtitle_key in (
                ("zh", story_title_zh, "subtitle_zh"),
                ("en", story_title_en, "subtitle_en"),
            ):
                variant = by_language.get(language)
                if variant is None:
                    continue
                snapshot = self._load_delivery_variant_snapshot(session, variant.delivery_variant_id)
                narration_prompt = fairy_tale_narration_prompt(language)
                variant_policy = dict(variant.asset_reuse_policy_json or {})
                chapter_key = str(
                    variant_policy.get("chapter_key") or (adaptation.source_id if adaptation is not None else "") or ""
                )
                intro_text = build_channel_intro_text(
                    title,
                    story_summary="" if chapter_key.startswith("odyssey-") else story_summary,
                    language=language,
                    chapter_key=chapter_key or None,
                    chapter_beats=list((adaptation.narrative_beats_json if adaptation is not None else []) or []),
                )
                existing = latest_channel_intro_package(
                    session,
                    project_id=str(context["project_id"]),
                    episode_id=episode_id,
                    language=language,
                    voice=snapshot.voice.voice,
                    speed=snapshot.voice.speed,
                    narration_prompt=narration_prompt,
                )
                if existing is not None and getattr(existing, subtitle_key) != intro_text:
                    existing = None
                if existing is not None:
                    packages[language] = existing
                    reused.append(existing.asset_id)
                else:
                    audio = _invoke_tts_provider(
                        _default_tts_provider,
                        intro_text,
                        snapshot.voice.voice,
                        snapshot.voice.speed,
                        narration_prompt,
                    )
                    packages[language] = persist_channel_intro_audio(
                        session,
                        project_id=str(context["project_id"]),
                        episode_id=episode_id,
                        visual_version_id=visual.visual_version_id,
                        audio=audio,
                        landscape_transition_path=cover.path,
                        voice=snapshot.voice.voice,
                        speed=snapshot.voice.speed,
                        narration_prompt=narration_prompt,
                        subtitle_zh=intro_text if language == "zh" else "",
                        subtitle_en=intro_text if language == "en" else "",
                        language=language,
                    )
                outro_text = build_channel_outro_text(language)
                existing_outro = latest_channel_outro_package(
                    session,
                    project_id=str(context["project_id"]),
                    episode_id=episode_id,
                    language=language,
                    voice=snapshot.voice.voice,
                    speed=snapshot.voice.speed,
                    narration_prompt=narration_prompt,
                )
                outro_key = "subtitle_en" if language == "en" else "subtitle_zh"
                if existing_outro is not None and getattr(existing_outro, outro_key) == outro_text:
                    outro_packages[language] = existing_outro
                    reused.append(existing_outro.asset_id)
                else:
                    outro_audio = _invoke_tts_provider(
                        _default_tts_provider,
                        outro_text,
                        snapshot.voice.voice,
                        snapshot.voice.speed,
                        narration_prompt,
                    )
                    outro_packages[language] = persist_channel_outro_audio(
                        session,
                        project_id=str(context["project_id"]),
                        episode_id=episode_id,
                        visual_version_id=visual.visual_version_id,
                        audio=outro_audio,
                        landscape_transition_path=cover.path,
                        voice=snapshot.voice.voice,
                        speed=snapshot.voice.speed,
                        narration_prompt=narration_prompt,
                        subtitle_zh=outro_text if language == "zh" else "",
                        subtitle_en=outro_text if language == "en" else "",
                        language=language,
                    )
            if not packages:
                raise ValueError("片头节点缺少可用的中英文交付分支")
            episode_no = self._require_episode_no(session, episode_id)
            artifact_ids = [package.asset_id for package in (*packages.values(), *outro_packages.values())]
            output_paths = {f"audio_{language}": package.audio_path for language, package in packages.items()}
            output_paths.update(
                {f"outro_audio_{language}": package.audio_path for language, package in outro_packages.items()}
            )
            output_paths["cover"] = cover.path
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type="channel_intro",
                node_key=str(context["node_key"]),
                artifact_ids=artifact_ids,
                reused_asset_ids=reused,
                output_paths=output_paths,
                errors=[],
            )
            return {
                "status": report["status"],
                "artifact_ids": artifact_ids,
                "reused_asset_ids": reused,
                "output_paths": output_paths,
                "intro_languages": sorted(packages),
                "outro_languages": sorted(outro_packages),
                "report": report,
            }

    def _handle_subtitle_timeline_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProductionNode
        from taletoon.picturebook.video_composer import (
            build_fairy_tale_packaging_subtitle_node,
            build_fairy_tale_subtitle_timeline_node,
        )

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("subtitle_timeline 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one()
            )
            if (variant.asset_reuse_policy_json or {}).get("packaging_only"):
                return build_fairy_tale_packaging_subtitle_node(
                    session,
                    project_id=str(context["project_id"]),
                    delivery_variant_id=str(context["delivery_variant_id"]),
                    episode_id=episode_id,
                    output_relative_dir=output_relative_dir,
                    idempotency_key=node.idempotency_key,
                )
            return build_fairy_tale_subtitle_timeline_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
            )

    def _handle_video_compose_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProductionNode
        from taletoon.picturebook.video_composer import (
            compose_fairy_tale_packaging_video_node,
            compose_fairy_tale_video_node,
        )

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("video_compose 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one()
            )
            if (variant.asset_reuse_policy_json or {}).get("packaging_only"):
                return compose_fairy_tale_packaging_video_node(
                    session,
                    project_id=str(context["project_id"]),
                    delivery_variant_id=str(context["delivery_variant_id"]),
                    episode_id=episode_id,
                    output_relative_dir=output_relative_dir,
                    idempotency_key=node.idempotency_key,
                )
            from taletoon.picturebook.video_composer import build_fairy_tale_subtitle_timeline_node

            build_fairy_tale_subtitle_timeline_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=f"{node.idempotency_key}:subtitle",
            )
            return compose_fairy_tale_video_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                ffmpeg_runner=self._automatic_provider_seams.ffmpeg_runner,
            )

    def _handle_quality_check_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant
        from taletoon.picturebook.fairy_tale_reporting import (
            get_episode_manifest_entry,
            record_fairy_tale_production_node_report,
        )
        from taletoon.picturebook.video_composer import validate_segment_manifest

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("quality_check 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one_or_none()
            )
            if variant is None:
                raise ValueError(f"delivery variant {context['delivery_variant_id']} 不存在")
            episode_no = self._require_episode_no(session, episode_id)
            episode_entry = get_episode_manifest_entry(
                variant.output_manifest_json,
                episode_no,
                chapter_run_id=(
                    str(context.get("chapter_run_id") or "")
                    or str((variant.asset_reuse_policy_json or {}).get("chapter_run_id") or "")
                    or None
                ),
            )
            nodes = dict(episode_entry.get("nodes") or {})
            compose_entry = nodes.get("video_compose") or nodes.get(str(context["node_key"]))
            if not compose_entry:
                raise RuntimeError("视频合成节点尚未写入产物清单，不能通过质量检查。")
            output_paths = dict(compose_entry.get("output_paths") or {})
            video_path = str(output_paths.get("video") or "")
            if not video_path or not Path(video_path).exists():
                raise RuntimeError("视频合成产物缺失，请修复视频节点后重试质量检查。")
            subtitle_path = str(output_paths.get("subtitle") or "")
            if not subtitle_path or not Path(subtitle_path).exists():
                raise RuntimeError("外置 SRT 字幕产物缺失，请修复字幕节点后重试质量检查。")
            packaging_only = bool((variant.asset_reuse_policy_json or {}).get("packaging_only"))
            manifest_path = str(output_paths.get("segment_manifest") or "")
            if packaging_only:
                source_media = dict((variant.asset_reuse_policy_json or {}).get("body_media") or {})
                source_video = str(dict(source_media.get(str(episode_no)) or {}).get("video") or "")
                if not Path(source_video).is_file():
                    raise RuntimeError("复用的正文视频缺失，不能通过包装交付质量检查。")
            else:
                if not manifest_path or not Path(manifest_path).exists():
                    raise RuntimeError("视频分段清单缺失，请修复视频节点后重试质量检查。")
                try:
                    validate_segment_manifest(json.loads(Path(manifest_path).read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError, ValueError) as exc:
                    raise RuntimeError(f"视频分段清单校验失败: {exc}") from exc
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
                artifact_ids=list(compose_entry.get("artifact_ids") or []),
                reused_asset_ids=list(compose_entry.get("reused_asset_ids") or []),
                output_paths={"video": video_path, "subtitle": subtitle_path},
                errors=[],
            )
        return {
            "status": report["status"],
            "artifact_ids": list(report.get("artifact_ids") or []),
            "reused_asset_ids": list(report.get("reused_asset_ids") or []),
            "output_paths": dict(report.get("output_paths") or {}),
            "report": report,
        }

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

    def _load_delivery_variant_snapshot(self, session: Session, delivery_variant_id: str) -> Any:
        from taletoon.db.models import PicturebookDeliveryVariant
        from taletoon.picturebook.production_models import load_production_config_snapshot

        variant = (
            session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=delivery_variant_id).one_or_none()
        )
        if variant is None:
            raise ValueError(f"delivery variant {delivery_variant_id} 不存在")
        return load_production_config_snapshot(
            variant.language,
            variant.production_config_snapshot_json,
        )

    def _node_output_relative_dir(
        self,
        session: Session,
        *,
        delivery_variant_id: str,
        node_type: str,
        node_key: str,
    ) -> str:
        episode_id = self._episode_id_from_node_context(node_type, node_key)
        if episode_id is None:
            return f"variants/{delivery_variant_id}"
        episode_no = self._require_episode_no(session, episode_id)
        return f"variants/{delivery_variant_id}/ep{episode_no:02d}"

    def _require_episode_no(self, session: Session, episode_id: str) -> int:
        from taletoon.db.models import StoryEpisodeRecord

        episode = session.query(StoryEpisodeRecord).filter_by(episode_id=episode_id).one_or_none()
        if episode is None:
            raise ValueError(f"episode {episode_id} 不存在")
        return int(episode.episode_no)

    def _episode_id_from_node_context(self, node_type: str, node_key: str) -> str | None:
        parts = node_key.split(":")
        if (
            node_type
            in {
                "cover_generation",
                "channel_intro",
                "comic_page_image",
                "tts_segment",
                "subtitle_timeline",
                "video_compose",
                "quality_check",
                "localization_script",
            }
            and len(parts) >= 2
        ):
            return parts[1]
        return None

    def _third_node_key_part(self, node_key: str) -> str | None:
        parts = node_key.split(":")
        if len(parts) < 3:
            return None
        return ":".join(parts[2:]).split(":run:", 1)[0]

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
                PicturebookProductionNode.node_type.in_(("story_plan", "character_design")),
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
            .filter(PicturebookProductionNode.node_type.in_(("story_plan", "character_design")))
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
            if node.node_type in {"story_plan", "character_design"}:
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
            result = handler(**context)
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
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.production_repositories import mark_node_succeeded

        payload = result if isinstance(result, dict) else {}
        artifact_ids = list(payload.get("artifact_ids") or [])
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
            _validate_picturebook_project_ready(session, project_id, require_pages=True, require_image_model=True)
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
            _validate_picturebook_project_ready(session, project_id, require_pages=True, require_tts_model=True)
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
            _validate_picturebook_project_ready(session, project_id, require_pages=True)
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
            _validate_picturebook_project_ready(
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
            _validate_picturebook_project_ready(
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
            _validate_picturebook_project_ready(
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
            _validate_picturebook_project_ready(session, project_id, require_image_model=True)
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

    def _run_story_library_review(self, task_id: str, *, story_id: str) -> None:
        from taletoon.llm.client import chat_json
        from taletoon.story_library.service import run_review

        with session_scope(self._database_url) as session:
            progress = self._make_progress(session, task_id)
            _mark_running(session, task_id)
            progress(STAGE_ANALYZING, "info", "读取故事原文与版本信息")
            progress(STAGE_ANALYZING, "info", "调用文本模型进行故事校验与规划")
            result = run_review(session, story_id, chat_json)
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
                        "adaptation": "fairy_tale_v3_adaptation_v1",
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

    # ------------------------------------------------------------- outcomes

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

    # --------------------------------------------------------------- queries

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


# ----------------------------------------------------------------- helpers


@dataclass(frozen=True)
class FairyTaleAutomaticProviderSeams:
    """Explicit test seam for the default automatic adapter's media providers."""

    image_provider: Any | None = None
    tts_provider: Any | None = None
    ffmpeg_runner: Any | None = None
    character_reviewer: Any | None = None
    planning_chat_json: Any | None = None


class PicturebookStageError(RuntimeError):
    """Raised when a picturebook full-pipeline stage has partial failures."""

    def __init__(self, message: str, *, summary: dict | None = None) -> None:
        super().__init__(message)
        self.summary = summary or {}


class FairyTaleAutomaticProductionAdapter:
    """Bridge abstract automation stages to existing production handlers.

    The adapter deliberately refuses stages that do not carry enough persisted
    production-node identity. This keeps the orchestration layer from
    fabricating a successful image, TTS, or video result.
    """

    _HANDLER_BY_STAGE = {
        "validating": "validating",
        "planning_story": "story_plan",
        "planning_storyboard": "planning_storyboard",
        "planning_comic_pages": "planning_comic_pages",
        "preparing_characters": "character_design",
        "generating_images": "comic_page_image",
        "generating_tts": "tts_segment",
        "composing_video": "video_compose",
        "delivering": "quality_check",
        "localize_and_deliver": "localize_and_deliver",
        "story_quality_gate": "story_quality_gate",
        "storyboard_quality_gate": "storyboard_quality_gate",
        "character_quality_gate": "character_quality_gate",
        "comic_page_quality_gate": "comic_page_quality_gate",
    }
    _METHOD_BY_HANDLER = {
        "validating": "_handle_automatic_validating_node",
        "story_plan": "_handle_confirmed_story_plan_node",
        "planning_storyboard": "_handle_automatic_storyboard_planning_node",
        "planning_comic_pages": "_handle_automatic_comic_page_planning_node",
        "character_design": "_handle_confirmed_character_design_node",
        "comic_page_image": "_handle_comic_page_image_node",
        "tts_segment": "_handle_tts_segment_node",
        "video_compose": "_handle_video_compose_node",
        "quality_check": "_handle_quality_check_node",
        "localize_and_deliver": "_handle_automatic_localize_and_deliver_node",
        "story_quality_gate": "_handle_automatic_quality_gate_node",
        "storyboard_quality_gate": "_handle_automatic_quality_gate_node",
        "character_quality_gate": "_handle_automatic_quality_gate_node",
        "comic_page_quality_gate": "_handle_automatic_quality_gate_node",
    }

    def __init__(self, runner: WorkbenchTaskRunner) -> None:
        self._runner = runner

    def run_node(self, node: Any, state: Any) -> Any:
        handler_name = self._HANDLER_BY_STAGE.get(str(node.node_type))
        if handler_name is None:
            raise ValueError(
                f"node={node.node_type} action=bind_existing_production_node "
                f"remediation=先完成对应计划节点再继续自动生产"
            )
        handler = getattr(self._runner, self._METHOD_BY_HANDLER[handler_name], None)
        if handler is None:
            handler = self._runner._production_node_handlers.get(handler_name)
        if handler is None:
            raise RuntimeError(f"现有生产节点处理器 {handler_name} 未注册。")
        with session_scope(self._runner._database_url) as session:
            task = _get_task(session, state.task_id)
            if task is None:
                if str(node.node_type) in {"planning_storyboard", "planning_comic_pages"}:
                    raise ValueError(
                        f"node={node.node_type} action=bind_existing_production_node "
                        "remediation=先完成对应计划节点再继续自动生产"
                    )
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
            self._runner._checkpoint_production_task(state.task_id, phase="before_node_start")
            payload = dict(task.input_payload or {})
            lock = getattr(getattr(state, "snapshot", None), "chapter_locks", {}).get(node.chapter_key)
            locked_variant_id = getattr(lock, "delivery_variant_id", None) if lock is not None else None

            persisted_type = {
                "comic_page_image": "comic_page_image",
                "tts_segment": "tts_segment",
                "video_compose": "video_compose",
                "quality_check": "quality_check",
            }.get(handler_name)
            if persisted_type is not None:
                from taletoon.db.models import PicturebookProductionNode

                variant_id = str(
                    locked_variant_id or payload.get("delivery_variant_id") or payload.get("variant_id") or ""
                )
                production_node_ids = tuple(getattr(node, "production_node_ids", ()) or ())
                if not production_node_ids:
                    raise ValueError(
                        f"automatic node {node.node_id} is missing production_node_ids; "
                        "legacy compatibility is fail-closed and requires explicit rebinding"
                    )
                rows = (
                    session.query(PicturebookProductionNode)
                    .filter(PicturebookProductionNode.id.in_(production_node_ids))
                    .all()
                )
                by_id = {row.id: row for row in rows}
                if len(by_id) != len(production_node_ids):
                    raise ValueError("one or more bound production nodes are missing")
                skipped_ids: list[int] = []
                runnable_ids: list[int] = []
                for production_node_id in production_node_ids:
                    persisted = by_id[production_node_id]
                    if persisted.parent_task_id != state.task_id:
                        raise ValueError(f"production node {production_node_id} does not belong to task")
                    if persisted.delivery_variant_id != variant_id:
                        raise ValueError(f"production node {production_node_id} has a different delivery variant")
                    if persisted.node_type != persisted_type:
                        raise ValueError(f"production node {production_node_id} has unexpected type")
                    key_parts = str(persisted.node_key or "").split(":")
                    persisted_episode_id = key_parts[1] if len(key_parts) > 1 else None
                    expected_episode_id = (
                        str(
                            getattr(lock, "episode_id", None)
                            or payload.get("episode_id")
                            or getattr(getattr(state, "snapshot", None), "episode_id", None)
                            or ""
                        )
                        or None
                    )
                    if expected_episode_id and persisted_episode_id != expected_episode_id:
                        raise ValueError(f"production node {production_node_id} has incompatible episode")
                    if expected_episode_id:
                        from taletoon.db.models import StoryAdaptationRecord, StoryEpisodeRecord

                        episode = (
                            session.query(StoryEpisodeRecord).filter_by(episode_id=expected_episode_id).one_or_none()
                        )
                        expected_adaptation_id = (
                            str(
                                getattr(lock, "adaptation_id", None)
                                or payload.get("adaptation_id")
                                or getattr(getattr(state, "snapshot", None), "adaptation_id", None)
                                or ""
                            )
                            or None
                        )
                        if episode is None or (
                            expected_adaptation_id and episode.adaptation_id != expected_adaptation_id
                        ):
                            raise ValueError(f"production node {production_node_id} has incompatible chapter")
                        adaptation = (
                            session.query(StoryAdaptationRecord)
                            .filter_by(
                                adaptation_id=episode.adaptation_id,
                                project_id=str(payload.get("project_id") or ""),
                            )
                            .one_or_none()
                        )
                        if adaptation is None or (
                            node.chapter_key and adaptation.source_id and adaptation.source_id != node.chapter_key
                        ):
                            raise ValueError(f"production node {production_node_id} has incompatible chapter")
                    if persisted.status == "succeeded":
                        skipped_ids.append(production_node_id)
                    elif persisted.status in {"pending", "retryable_failed", "blocked"}:
                        runnable_ids.append(production_node_id)
                    else:
                        raise ValueError(f"production node {production_node_id} is not retryable: {persisted.status}")
                session.commit()
                for production_node_id in runnable_ids:
                    execute = self._runner._execute_production_node
                    if "raise_on_failure" in inspect.signature(execute).parameters:
                        execute(state.task_id, production_node_id, raise_on_failure=True)
                    else:
                        execute(state.task_id, production_node_id)
                    with session_scope(self._runner._database_url) as status_session:
                        persisted = status_session.get(PicturebookProductionNode, production_node_id)
                        status = str(getattr(persisted, "status", "") or "")
                    if status != "succeeded":
                        raise RuntimeError(
                            f"persisted production node {production_node_id} did not succeed: {status or 'missing'}"
                        )
                return {
                    "production_node_ids": list(production_node_ids),
                    "skipped_production_node_ids": skipped_ids,
                }
        snapshot = getattr(state, "snapshot", None)
        project_id = getattr(snapshot, "project_id", None) or payload.get("project_id")
        context = dict(payload)
        context.update(
            {
                "task_id": state.task_id,
                "job_id": state.task_id,
                "project_id": project_id,
                "chapter_key": node.chapter_key,
                "node_id": node.node_id,
                "node_key": node.node_id,
                "node_type": handler_name,
                "automatic_stage": node.node_type,
                "delivery_variant_id": payload.get("delivery_variant_id") or payload.get("variant_id"),
            }
        )
        if lock is not None:
            context.update(lock.model_dump())
        return handler(**context)

    def get_existing_asset(self, node: Any, state: Any) -> None:
        return None


class CharacterDesignStageError(PicturebookStageError):
    """A character-sheet provider failure that is safe to retry."""

    retryable = True


class TaskCancelledError(RuntimeError):
    """Raised at a cooperative task cancellation checkpoint."""


class TaskPausedError(RuntimeError):
    """Raised at a cooperative production-task pause checkpoint."""

    retryable = True


class TaskCancellationError(RuntimeError):
    """Raised when active work cannot be stopped safely before deletion."""


class AutomaticTaskNotFoundError(ValueError):
    """Raised when an automatic-production task id is not owned by this API."""


class AutomaticTaskConflictError(ValueError):
    """Raised when an automatic-production control conflicts with task state."""


def _automatic_state_result(state: Any) -> dict[str, Any]:
    planned_nodes = [_dump_automation_value(node) for node in state.nodes]
    retry_history = list(state.retry_history)
    return {
        "automation_result": {
            "chapter_cursor": state.chapter_cursor,
            "completed_nodes": [_dump_automation_value(node) for node in state.completed_nodes],
            "planned_nodes": planned_nodes,
            "recovery_targets": [target.model_dump(mode="json") for target in state.recovery_targets],
            "retry_history": retry_history,
        },
        "retry_history": retry_history,
    }


def _dump_automation_value(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return dict(value)
    return dict(vars(value))


def _automatic_current_stage(state: Any) -> str:
    """Return the node stage that explains a paused or recoverable task."""
    nodes = tuple(getattr(state, "nodes", ()) or ())
    for status in ("running", "blocked", "pending"):
        for node in nodes:
            if getattr(node, "status", None) == status:
                return str(getattr(node, "node_type", "") or "")
    return str(getattr(state, "chapter_cursor", "") or "paused")


def _automatic_node_event_type(node: Any, state: Any) -> str:
    """Classify node callbacks without conflating partial and terminal work."""
    status = str(getattr(node, "status", "") or "").casefold()
    if status in {"failed", "retryable_failed", "blocked"}:
        return "failed"
    if status == "running":
        return "stage_start"
    if status in {"succeeded", "skipped"}:
        nodes = tuple(getattr(state, "nodes", ()) or ())
        if nodes and all(
            str(getattr(item, "status", "") or "").casefold() in {"succeeded", "skipped"} for item in nodes
        ):
            return "completed"
        return "partial"
    return "stage_progress"


def _automatic_submission_response(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    status = str(task.get("status") or "queued")
    return task | {
        "scope": payload.get("scope"),
        "story_version_id": payload.get("story_version_id"),
        "next_action": (
            "等待后台任务执行"
            if status in {"queued", "running"}
            else "继续自动生产"
            if status == "paused"
            else "查看已生成产物"
            if status == "succeeded"
            else "检查失败原因后继续"
        ),
    }


def _is_retryable_production_error(exc: Exception) -> bool:
    from taletoon.image_generation.client import ImageGenerationError
    from taletoon.multimodal.client import MultimodalError
    from taletoon.picturebook.tts_client import TtsGenerationError

    if bool(getattr(exc, "retryable", False)):
        return True
    if str(getattr(exc, "code", "") or "").strip().lower() in {
        "adaptation_llm_failed",
        "storyboard_llm_failed",
    }:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    lowered = str(exc).strip().lower()
    if isinstance(exc, ImageGenerationError):
        if any(
            token in lowered
            for token in (
                "图片模型名称不正确",
                "图片编辑请求缺少",
                "图片生成权限未开启",
                "当前分组不支持该图片模型",
                "图片供应商网关转发异常",
                "http 400",
                "http 401",
                "http 403",
                "http 404",
            )
        ):
            return False
        return any(token in lowered for token in ("timed out", "could not reach image api", "http 503"))
    if isinstance(exc, TtsGenerationError):
        status_code = _http_status_code_from_error_message(lowered)
        if status_code is not None:
            if 500 <= status_code < 600:
                return True
            if 400 <= status_code < 500:
                return False
        return any(token in lowered for token in ("could not reach tts api", "timed out", "timeout"))
    if isinstance(exc, MultimodalError):
        return "response was not valid json" in lowered
    return any(
        token in lowered
        for token in (
            "timed out",
            "timeout",
            "http 502",
            "http 503",
            "502 bad gateway",
            "server disconnected",
            "connection reset",
            "tunnel connection failed",
            "unexpected_eof",
            "temporar",
        )
    )


def _http_status_code_from_error_message(message: str) -> int | None:
    match = re.search(r"\bhttp\s+(\d{3})\b", message)
    if match is None:
        return None
    return int(match.group(1))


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


def _normalize_picturebook_production_scope(production_scope: str | None) -> str:
    scope = (production_scope or "episode").strip().lower()
    if scope not in {"episode", "full_story"}:
        raise ValueError("production_scope 只支持 episode 或 full_story")
    return scope


def _worker_supports_keyword(worker: Any, keyword: str) -> bool:
    try:
        parameters = inspect.signature(worker).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == keyword or parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters)


def _resolve_picturebook_episode_scope(
    session: Session,
    *,
    project: PicturebookProject,
    adaptation_id: str,
    episode_no: int | None,
    production_scope: str,
    legacy_scope: bool,
) -> int:
    from taletoon.picturebook.fairy_tale_repositories import get_adaptation_by_id, list_episodes

    adaptation = get_adaptation_by_id(session, adaptation_id)
    if adaptation is None or adaptation.project_id != project.project_id:
        raise ValueError("adaptation 不属于该项目或不存在")
    episodes = list_episodes(session, adaptation_id)

    pacing = str(adaptation.pacing_preference or "auto").strip().lower()

    if not legacy_scope and production_scope == "full_story" and pacing == "serial":
        raise ValueError(
            "production_scope=full_story 仅适用于 single_story/auto/long 项目；"
            "serial 模式请提供 episode_no 并使用 production_scope=episode"
        )
    if (
        not legacy_scope
        and production_scope == "episode"
        and pacing != "serial"
        and len(episodes) == 1
        and bool(getattr(episodes[0], "is_final_episode", False))
    ):
        raise ValueError(
            "production_scope=episode 不适用于完整故事单集计划；"
            "single_story/auto/long 的单集计划请使用 production_scope=full_story"
        )

    if production_scope == "episode":
        if episode_no is None:
            raise ValueError("production_scope=episode 时必须提供 episode_no")
        return episode_no

    if len(episodes) != 1:
        raise ValueError("full_story 需要唯一的完整故事单集计划，请先生成 non-serial 的单集版本")
    if adaptation.status != "confirmed":
        raise ValueError("full_story 仅适用于已确认的完整故事单集计划，请先确认当前改编版本后再提交")
    full_story_episode = episodes[0]
    if not bool(getattr(full_story_episode, "is_final_episode", False)):
        raise ValueError(
            "full_story 仅适用于 is_final_episode=True 的完整故事单集计划；"
            "当前计划不完整或已损坏，请重新生成 non-serial 的单集版本后再提交"
        )
    resolved_episode_no = episodes[0].episode_no
    if episode_no is not None and episode_no != resolved_episode_no:
        raise ValueError(f"full_story 只能生成完整故事单集，第 {resolved_episode_no} 集才是当前可生产目标")
    return resolved_episode_no


def _validate_picturebook_project_ready(
    session: Session,
    project_id: str,
    *,
    require_pages: bool = False,
    require_image_model: bool = False,
    require_tts_model: bool = False,
) -> None:
    """Fail fast with actionable messages before starting long provider calls."""
    from taletoon.model_settings.service import get_model_settings
    from taletoon.picturebook.repositories import get_picturebook_project, list_picturebook_pages

    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在，请重新选择项目。")
    if require_pages and not list_picturebook_pages(session, project_id):
        raise ValueError("绘本项目还没有分页脚本，请先点击“生成分镜与 Prompt”。")

    settings = get_model_settings()
    if require_image_model:
        image = settings.image
        if not image.enabled:
            raise ValueError("图片生成模型未启用，请先在“模型设置”里启用图片生成模型。")
        if not image.has_api_key:
            raise ValueError("图片生成模型缺少 API Key，请在 .env 配置 IMAGE_API_KEY。")
        if not image.base_url or not image.model_name:
            raise ValueError("图片生成模型配置不完整，请检查 Base URL 和模型名称。")
    if require_tts_model:
        tts = settings.tts
        if not tts.enabled:
            raise ValueError("TTS 模型未启用，请先在“模型设置”里启用语音 TTS 模型。")
        if not tts.has_api_key:
            raise ValueError("TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY 或 OPENAI_API_KEY。")
        if not tts.base_url or not tts.model_name:
            raise ValueError("TTS 模型配置不完整，请检查 Base URL 和模型名称。")


def _raise_if_picturebook_stage_failed(stage_name: str, summary: dict, next_stage_name: str) -> None:
    failed = int(summary.get("failed") or 0)
    if failed <= 0:
        return
    generated = int(summary.get("generated") or 0)
    skipped = int(summary.get("skipped") or 0)
    failed_pages = summary.get("failed_pages") or []
    page_text = f"失败页：{', '.join(f'第 {page} 页' for page in failed_pages)}。" if failed_pages else ""
    raise PicturebookStageError(
        f"{stage_name}失败：成功 {generated}，失败 {failed}，跳过 {skipped}。"
        f"{page_text}已停止后续{next_stage_name}，避免生成残缺视频。"
    )


def _comic_episode_image_failure_message(episode_no: int, image_summary: dict) -> str:
    failed_details = image_summary.get("failed_page_details") or []
    if failed_details:
        detail_text = "；".join(
            f"第 {item.get('page_no', '?')} 页：{item.get('error', '未知错误')}" for item in failed_details
        )
        detail_text = f"失败原因：{detail_text}。"
    else:
        failed_pages = image_summary.get("failed_pages") or []
        page_text = "、".join(f"第 {page} 页" for page in failed_pages)
        detail_text = f"失败页：{page_text}。" if page_text else ""
    return (
        f"第 {episode_no} 集图片阶段失败：成功 {image_summary.get('generated', 0)}，"
        f"失败 {len(image_summary.get('failed_pages') or [])}，"
        f"跳过 {image_summary.get('skipped', 0)}。{detail_text}"
    )


def _character_design_failure_message(summary: dict) -> str:
    details = summary.get("failed_sheet_details") or []
    detail_text = "；".join(
        f"{item.get('character_id')}/{item.get('form_key')}：{item.get('error_type')} {item.get('error_detail')}"
        for item in details[:3]
    )
    suffix = f"失败原因：{detail_text}" if detail_text else "失败原因未返回"
    return (
        f"角色设定图生成失败：成功 {summary.get('generated', 0)}，"
        f"失败 {len(summary.get('failed_sheets') or [])}，"
        f"跳过 {summary.get('skipped', 0)}。{suffix}"
    )


def _comic_episode_image_partial_summary(
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    episode_no: int,
    image_summary: dict,
) -> dict:
    warning = {
        "error_code": "partial_success",
        "message": "部分漫画页图片生成失败，已停止后续配音与视频合成，可重试失败页。",
        "failed_pages": list(image_summary.get("failed_pages") or []),
        "failed_page_details": list(image_summary.get("failed_page_details") or []),
    }
    return {
        "project_id": project_id,
        "adaptation_id": adaptation_id,
        "visual_version_id": visual_version_id,
        "episode_id": episode_id,
        "episode_no": episode_no,
        "outcome": "partial_success",
        "images": image_summary,
        "warnings": [warning],
    }


def _comic_episode_legacy_compatibility_summary(
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    episode_no: int,
    image_summary: dict,
) -> dict:
    legacy_pages = list(image_summary.get("legacy_unverified_pages") or [])
    warning = {
        "error_code": "legacy_unverified_pages",
        "message": ("本集包含历史未审计页面；已保留页面和图片供阅读，请逐页重新生成后再继续配音和视频合成。"),
        "action": "regenerate_legacy_pages",
        "legacy_unverified_pages": legacy_pages,
    }
    return {
        "project_id": project_id,
        "adaptation_id": adaptation_id,
        "visual_version_id": visual_version_id,
        "episode_id": episode_id,
        "episode_no": episode_no,
        "outcome": "compatibility_blocked",
        "images": image_summary,
        "warnings": [warning],
    }


def _map_error(exc: Exception) -> tuple[str, str, dict]:
    """Map an exception to (error_code, chinese_message, diagnostic_payload)."""
    from taletoon.picturebook.fairy_tale_production import EpisodeNotConfirmedError
    from taletoon.picturebook.fairy_tale_service import FairyTalePlanningError
    from taletoon.picturebook.series_production import SeriesChapterActionRequiredError

    if isinstance(exc, FairyTalePlanningError):
        return (
            exc.code or "storyboard_revision_required",
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "status": exc.status or "storyboard_revision_required",
                "remediation": exc.remediation,
            },
        )

    if isinstance(exc, EpisodeNotConfirmedError):
        return (
            "fairy_tale_production_blocked",
            str(exc),
            {"type": type(exc).__name__, "detail": str(exc), "retryable": False},
        )

    if isinstance(exc, SeriesChapterActionRequiredError):
        payload = exc.target.to_event_payload()
        payload["type"] = type(exc).__name__
        payload["detail"] = str(exc)
        payload["retryable"] = False
        return (
            "series_chapter_action_required",
            str(exc),
            payload,
        )

    if isinstance(exc, ValueError):
        return (
            "invalid_input",
            f"参数校验失败：{exc}",
            {"type": type(exc).__name__, "detail": str(exc)},
        )

    if isinstance(exc, PicturebookStageError):
        return (
            "picturebook_stage_failed",
            str(exc),
            {"type": type(exc).__name__, "detail": str(exc), "summary": getattr(exc, "summary", {})},
        )

    if isinstance(exc, PicturebookQualityGateError):
        return (
            "picturebook_quality_blocked",
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "project_id": exc.project_id,
                "generation_mode": exc.generation_mode,
                "page_no": exc.page_no,
                "stage": exc.stage,
                "issues": exc.issues,
            },
        )

    if isinstance(exc, PicturebookVideoError):
        return (
            getattr(exc, "error_code", "picturebook_video_failed"),
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "page_no": getattr(exc, "page_no", None),
            },
        )

    return (
        "internal_error",
        "任务执行过程中发生未预期的错误，请重试或查看诊断详情。",
        {
            "type": type(exc).__name__,
            "detail": str(exc),
            "traceback": traceback.format_exc(),
        },
    )


def _failure_stage(error_code: str) -> str:
    if error_code == "invalid_input":
        return STAGE_VALIDATING
    if error_code == "series_chapter_action_required":
        return "failed_action_required"
    return STAGE_ANALYZING


def _provider_diagnostic(exc: Exception) -> dict[str, Any]:
    """Build safe provider diagnostics without copying secrets or raw bodies."""
    raw_status = getattr(exc, "status_code", None) or getattr(exc, "http_status", None)
    if raw_status is None:
        match = re.search(r"\bHTTP\s+(\d{3})\b", str(exc), flags=re.IGNORECASE)
        raw_status = int(match.group(1)) if match else None
    provider = getattr(exc, "provider", None) or getattr(exc, "provider_name", None)
    model = getattr(exc, "model", None) or getattr(exc, "model_name", None)
    detail = str(exc)
    redacted = re.sub(
        r"(?i)(api[-_ ]?key|authorization|cookie|token)[=:][^,; ]+",
        r"\1=[REDACTED]",
        detail,
    )[:500]
    retryable = (
        bool(getattr(exc, "retryable", False))
        or isinstance(exc, (TimeoutError, ConnectionError))
        or raw_status in {408, 429, 500, 502, 503, 504}
    )
    payload: dict[str, Any] = {
        "provider": str(provider) if provider else None,
        "model": str(model) if model else None,
        "http_status": int(raw_status) if raw_status is not None else None,
        "retryable": retryable,
        "response_summary": redacted,
    }
    if payload["http_status"] in {400, 401, 403}:
        payload["remediation"] = "检查 provider、模型名称、权限和项目配置后重试。"
    elif payload["http_status"] in {408, 429, 500, 502, 503, 504} or retryable:
        payload["remediation"] = "上游或网络错误，可按任务节点重试。"
    else:
        payload["remediation"] = "检查输入、资产和本地媒体工具后重试。"
    return payload


# Module-level singleton used by the API layer.
runner = WorkbenchTaskRunner()
