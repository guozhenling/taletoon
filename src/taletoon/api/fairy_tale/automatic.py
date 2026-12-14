"""Automatic chapter/series production and the series chapter overview."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import select

from taletoon.api.fairy_tale.common import (
    AutomaticProductionRequest,
    AutomaticRetryRequest,
    AutomaticSeriesProductionRequest,
    _automatic_http_error,
    _chapter_visual_version_lock_detail,
    _http_400,
    _http_404,
    _http_409,
    _serialize_chapter_target,
    _submit_automatic_production,
)
from taletoon.config import Settings
from taletoon.db.models import (
    StoryAdaptationRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_repositories import (
    serialize_adaptation,
)
from taletoon.picturebook.production_repositories import get_series_chapter_variant
from taletoon.picturebook.series_production import (
    ChapterContinueTarget,
    get_chapter_continue_target,
    missing_chapter_character_forms,
    validate_chapter_visual_version,
)
from taletoon.story_library.schemas import SeriesVisualVersionRequest
from taletoon.story_library.series_repositories import (
    get_chapter_run,
    list_series_chapters,
    lock_chapter_visual_version,
    resolve_series,
)
from taletoon.workbench.runner import (
    runner,
)

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


@router.post(
    "/fairy-tale-series/{series_id}/chapters/{chapter_key}/automatic-production", summary="启动当前章节自动生产"
)
def submit_automatic_chapter_production(series_id: str, chapter_key: str, request: AutomaticProductionRequest) -> dict:
    return _submit_automatic_production(
        scope="chapter", series_id=series_id, chapter_key=chapter_key, config=request.config
    )


@router.post("/fairy-tale-series/{series_id}/automatic-production", summary="启动系列全部章节自动生产")
def submit_automatic_series_production(series_id: str, request: AutomaticSeriesProductionRequest) -> dict:
    return _submit_automatic_production(
        scope="full_series",
        series_id=series_id,
        chapter_key=request.chapter_key,
        config=request.config,
    )


@router.get("/fairy-tale-automatic-production/{task_id}", summary="读取童话自动生产任务详情")
def automatic_production_details(task_id: str) -> dict:
    try:
        return runner.get_fairy_tale_automatic_production_details(task_id)
    except Exception as exc:  # noqa: BLE001 - normalize this public API boundary
        raise _automatic_http_error(exc) from exc


@router.post("/fairy-tale-automatic-production/{task_id}/pause", summary="暂停童话自动生产")
def pause_automatic_production(task_id: str) -> dict:
    try:
        return runner.pause_fairy_tale_automatic_production(task_id)
    except Exception as exc:  # noqa: BLE001 - normalize this public API boundary
        raise _automatic_http_error(exc) from exc


@router.post("/fairy-tale-automatic-production/{task_id}/resume", summary="继续童话自动生产")
def resume_automatic_production(task_id: str) -> dict:
    try:
        return runner.resume_fairy_tale_automatic_production(task_id)
    except Exception as exc:  # noqa: BLE001 - normalize this public API boundary
        raise _automatic_http_error(exc) from exc


@router.post("/fairy-tale-automatic-production/{task_id}/retry", summary="重试童话自动生产失败节点")
def retry_automatic_production(task_id: str, request: AutomaticRetryRequest) -> dict:
    try:
        return runner.retry_fairy_tale_automatic_production(task_id, resume_target=request.resume_target)
    except Exception as exc:  # noqa: BLE001 - normalize this public API boundary
        raise _automatic_http_error(exc) from exc


def _chapter_production_task_id(session, run_id: str) -> str | None:
    """The newest production job for a chapter run, so the series page can open its production page."""
    jobs = (
        session.query(WorkbenchTask)
        .filter(WorkbenchTask.task_type == "picturebook_production_job")
        .order_by(WorkbenchTask.submitted_at.desc())
        .limit(200)
        .all()
    )
    return next((job.task_id for job in jobs if (job.input_payload or {}).get("chapter_run_id") == run_id), None)


def _serialize_series_chapter(session, series_id: str, chapter, *, status: str | None = None) -> dict[str, Any]:
    run = get_chapter_run(session, series_id, chapter.chapter_key)
    target: ChapterContinueTarget | None = None
    target_error = ""
    if run is not None:
        try:
            target = get_chapter_continue_target(
                session,
                series_id=series_id,
                chapter_key=chapter.chapter_key,
            )
        except ValueError as exc:
            target_error = str(exc)

    effective_status = str(run.status if run is not None else "not_started")
    if status is not None and effective_status != status:
        return {}
    visual_version_id = (
        str(run.visual_version_id)
        if run is not None and run.visual_version_id
        else target.visual_version_id
        if target is not None
        else None
    )
    missing = [
        {"character_id": item.character_id, "form_key": item.form_key}
        for item in (target.missing_forms if target is not None else ())
    ]
    variant = (
        get_series_chapter_variant(
            session,
            project_id=run.project_id,
            chapter_run_id=run.run_id,
        )
        if run is not None
        else None
    )
    manifest = dict(variant.output_manifest_json or {}) if variant is not None else {}
    return {
        "chapter_key": chapter.chapter_key,
        "chapter_no": chapter.chapter_no,
        "title_zh": chapter.title_zh,
        "title_en": chapter.title_en,
        "status": effective_status,
        "required_roles": list(chapter.required_character_forms_json or []),
        "locked_visual_version_id": visual_version_id,
        "current_visual_version_id": visual_version_id,
        "missing_forms": missing,
        "delivery_available": bool(
            variant is not None and (variant.status in {"succeeded", "completed"} or manifest.get("episodes"))
        ),
        "recent_activity": {
            "updated_at": run.updated_at.isoformat() if run is not None and run.updated_at else None,
            "status": effective_status,
        },
        "last_activity_at": run.updated_at.isoformat() if run is not None and run.updated_at else None,
        "run_id": run.run_id if run is not None else None,
        "production_task_id": _chapter_production_task_id(session, run.run_id) if run is not None else None,
        "target_error": target_error,
        "target": target.to_event_payload() if target is not None else None,
    }


@router.get("/fairy-tale-series/{series_id}/overview", summary="读取系列章节总览")
def series_overview(
    series_id: str,
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    allowed_statuses = {
        "not_started",
        "waiting_character_review",
        "waiting_storyboard_confirmation",
        "planning",
        "project_setup",
        "generating",
        "quality_review",
        "completed",
        "failed_action_required",
    }
    if status is not None and status not in allowed_statuses:
        raise _http_400("不支持的系列章节状态筛选")
    with session_scope(Settings().database_url) as session:
        series = resolve_series(session, series_id)
        if series is None:
            raise _http_404("系列不存在")
        canonical_series_id = series.series_id
        chapters = [
            payload
            for chapter in list_series_chapters(session, series_id=canonical_series_id)
            if (payload := _serialize_series_chapter(session, canonical_series_id, chapter, status=status))
        ]
        return {
            "series_id": series.series_id,
            "series_key": series.series_key,
            "root_story_id": series.root_story_id,
            "project_id": series.project_id,
            "active_visual_version_id": series.active_visual_version_id,
            "chapters": chapters,
            "status": status or "all",
        }


@router.get(
    "/fairy-tale-series/{series_id}/chapters/{chapter_key}/storyboard",
    summary="读取系列章节故事规划与分镜",
)
def series_chapter_storyboard(series_id: str, chapter_key: str) -> dict[str, Any]:
    """Return the latest draft or confirmed plan for one shared-project chapter."""
    with session_scope(Settings().database_url) as session:
        series = resolve_series(session, series_id)
        if series is None:
            raise _http_404("系列不存在")
        chapter = next(
            (
                item
                for item in list_series_chapters(session, series_id=series.series_id)
                if item.chapter_key == chapter_key
            ),
            None,
        )
        if chapter is None:
            raise _http_404("章节不存在")
        if not series.project_id:
            return {
                "series_id": series.series_id,
                "chapter_key": chapter_key,
                "ready": False,
                "status": "not_started",
                "message": "尚未生成本章故事规划。",
                "story_map": [],
                "episodes": [],
            }
        latest = session.scalar(
            select(StoryAdaptationRecord)
            .where(StoryAdaptationRecord.project_id == series.project_id)
            .where(StoryAdaptationRecord.source_id == chapter_key)
            .order_by(
                StoryAdaptationRecord.is_current.desc(),
                StoryAdaptationRecord.version.desc(),
                StoryAdaptationRecord.id.desc(),
            )
        )
        if latest is None:
            return {
                "series_id": series.series_id,
                "chapter_key": chapter_key,
                "ready": False,
                "status": "planning",
                "message": "规划任务尚未保存结果，请在任务中心查看进度。",
                "story_map": [],
                "episodes": [],
            }
        draft = _ft()._restore_source_context(
            session,
            serialize_adaptation(latest, session=session),
            chapter_key,
            latest.source_version_id,
        )
        return {
            "series_id": series.series_id,
            "chapter_key": chapter_key,
            "project_id": series.project_id,
            "adaptation_id": latest.adaptation_id,
            "version": latest.version,
            "plan_hash": latest.plan_hash,
            "status": latest.status,
            "ready": bool(draft.story_map or draft.episodes),
            "message": "故事规划已生成，确认后才能进入角色和生产阶段。",
            "full_synopsis": draft.full_synopsis,
            "story_map": [node.model_dump() for node in draft.story_map],
            "episodes": [
                {
                    "episode_no": episode.episode_no,
                    "title": episode.title,
                    "summary": episode.summary,
                    "ending_type": episode.ending_type.value,
                    "is_final_episode": episode.is_final_episode,
                    "frames": [
                        {
                            "frame_no": frame.frame_no,
                            "narration": frame.narration,
                            "subtitle_text": frame.subtitle_text,
                            "visual_action": frame.visual_action,
                            "characters_on_screen": frame.characters_on_screen,
                            "location": frame.location,
                        }
                        for frame in episode.frames
                    ],
                }
                for episode in draft.episodes
            ],
        }


@router.post("/fairy-tale-series/{series_id}/chapters/{chapter_key}/continue", summary="继续制作系列章节")
def continue_series_chapter(series_id: str, chapter_key: str) -> dict[str, Any]:
    setup_target: ChapterContinueTarget | None = None
    production_target: ChapterContinueTarget | None = None
    with session_scope(Settings().database_url) as session:
        series = resolve_series(session, series_id)
        if series is None:
            raise _http_404("系列不存在")
        canonical_series_id = series.series_id
        try:
            target = get_chapter_continue_target(
                session,
                series_id=canonical_series_id,
                chapter_key=chapter_key,
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        payload: dict[str, Any] = {"target": _serialize_chapter_target(target)}
        if target.stage in {"project_setup", "planning"}:
            setup_target = target
        elif target.stage == "production":
            production_target = target

    # The target lookup may provision the shared project and chapter run.  Do
    # not submit a task while that transaction is still open: _submit opens a
    # second SQLite session and needs the first write transaction to be
    # committed before it can insert the workbench task.
    if setup_target is not None:
        try:
            payload["task"] = runner.submit_series_chapter_setup(
                series_id=setup_target.series_id,
                chapter_key=setup_target.chapter_key,
            )
            payload["target"]["task_id"] = payload["task"].get("task_id")
            payload["target"]["next_action"] = "任务中心可查看规划进度；完成后刷新本章继续审核故事规划。"
        except ValueError as exc:
            raise _http_409(
                {
                    "code": "series_project_setup_failed",
                    "message": str(exc),
                    "retryable": True,
                    "next_action": "请重试本章继续制作。",
                    "series_id": setup_target.series_id,
                    "chapter_key": setup_target.chapter_key,
                    "project_id": setup_target.project_id,
                }
            ) from exc
    elif production_target is not None:
        try:
            payload["task"] = runner.submit_series_chapter_production(
                series_id=production_target.series_id,
                chapter_key=production_target.chapter_key,
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
    return payload


@router.get(
    "/fairy-tale-series/{series_id}/chapters/{chapter_key}/character-preparation",
    summary="读取章节角色准备缺口",
)
def series_chapter_character_preparation(series_id: str, chapter_key: str) -> dict[str, Any]:
    with session_scope(Settings().database_url) as session:
        series = resolve_series(session, series_id)
        if series is None:
            raise _http_404("系列不存在")
        canonical_series_id = series.series_id
        try:
            target = get_chapter_continue_target(
                session,
                series_id=canonical_series_id,
                chapter_key=chapter_key,
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {
            "series_id": canonical_series_id,
            "chapter_key": chapter_key,
            "visual_version_id": target.visual_version_id,
            "required_forms": [
                {"character_id": item["character_id"], "form_key": item.get("form_key", "default")}
                for item in next(
                    chapter.required_character_forms_json
                    for chapter in list_series_chapters(session, series_id=canonical_series_id)
                    if chapter.chapter_key == chapter_key
                )
            ],
            "missing_forms": [
                {"character_id": item.character_id, "form_key": item.form_key} for item in target.missing_forms
            ],
            "target": _serialize_chapter_target(target),
        }


@router.post(
    "/fairy-tale-series/{series_id}/chapters/{chapter_key}/visual-version",
    summary="迁移未完成章节视觉版本",
)
def migrate_series_chapter_visual_version(
    series_id: str,
    chapter_key: str,
    request: SeriesVisualVersionRequest,
) -> dict[str, Any]:
    with session_scope(Settings().database_url) as session:
        series = resolve_series(session, series_id)
        if series is None:
            raise _http_404("系列不存在")
        canonical_series_id = series.series_id
        run = get_chapter_run(session, canonical_series_id, chapter_key)
        if run is not None and run.status == "completed":
            raise _http_409(
                {
                    "code": "completed_chapter_locked",
                    "message": "已完成章节不能迁移视觉版本",
                    "chapter_run_id": run.run_id,
                }
            )
        try:
            validate_chapter_visual_version(
                session,
                series_id=canonical_series_id,
                chapter_key=chapter_key,
                visual_version_id=request.visual_version_id,
            )
            target = get_chapter_continue_target(
                session,
                series_id=canonical_series_id,
                chapter_key=chapter_key,
            )
            missing = missing_chapter_character_forms(
                session,
                visual_version_id=request.visual_version_id,
                chapter_key=chapter_key,
            )
        except ValueError as exc:
            raise _http_409(
                {
                    "code": "invalid_visual_version_target",
                    "message": str(exc),
                }
            ) from exc
        if missing:
            raise _http_409(
                {
                    "code": "missing_character_forms",
                    "message": "目标视觉版本缺少章节所需的已审核角色形态",
                    "chapter_run_id": target.run_id,
                    "missing_forms": [
                        {"character_id": item.character_id, "form_key": item.form_key} for item in missing
                    ],
                }
            )
        try:
            run = lock_chapter_visual_version(
                session,
                run_id=target.run_id,
                visual_version_id=request.visual_version_id,
            )
        except ValueError as exc:
            raise _http_409(_chapter_visual_version_lock_detail(run_id=target.run_id, message=str(exc))) from exc
        return {
            "series_id": canonical_series_id,
            "chapter_key": chapter_key,
            "chapter_run_id": run.run_id,
            "visual_version_id": run.visual_version_id,
            "status": run.status,
        }
