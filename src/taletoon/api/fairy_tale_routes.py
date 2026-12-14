"""童话漫画短片 v2 API 路由。

独立于旧 ``PicturebookCreateRequest`` 历史行为：新 schema 拒绝教学/限制字段（返回 422）。
预览阶段（来源/草稿/分集/分镜/确认）不触发任何图片、TTS、视频 provider 调用。
"""

from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from taletoon.config import Settings
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookPage,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_models import StorySourceReviewStatus
from taletoon.picturebook.fairy_tale_prompts import ADAPTATION_PROMPT_VERSION
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
from taletoon.picturebook.fairy_tale_repositories import (
    confirm_adaptation,
    create_story_adaptation,
    get_latest_adaptation,
    is_plan_stale,
    serialize_adaptation,
)
from taletoon.picturebook.fairy_tale_review_service import review_plan, review_plan_contract
from taletoon.picturebook.fairy_tale_service import (
    FairyTalePlanningError,
    build_adaptation_draft,
    build_episode_plan,
    compute_plan_hash,
    estimate_costs,
)
from taletoon.picturebook.fairy_tale_workbench import (
    SOURCE_FILTERS,
    build_source_summary,
    list_workbench_sources,
    summarize_project,
)
from taletoon.picturebook.production_repositories import get_series_chapter_variant
from taletoon.picturebook.repositories import (
    archive_picturebook_project,
    get_picturebook_project,
    hard_delete_picturebook_project,
    restore_picturebook_project,
)
from taletoon.picturebook.schemas import ProjectStatus
from taletoon.picturebook.series_production import (
    ChapterContinueTarget,
    get_chapter_continue_target,
    missing_chapter_character_forms,
    validate_chapter_visual_version,
)
from taletoon.picturebook.storage import get_picturebook_output_root
from taletoon.picturebook.voice_catalog import (
    VoicePreviewUnavailable,
    get_fairy_tale_voice_preview_path,
    list_fairy_tale_voices,
)
from taletoon.story_library.fidelity import evaluate_fidelity
from taletoon.story_library.repositories import get_story, serialize_story
from taletoon.story_library.schemas import SeriesVisualVersionRequest
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import (
    get_chapter_run,
    list_series_chapters,
    lock_chapter_visual_version,
    resolve_series,
)
from taletoon.story_library.source_resolver import resolve_story_library_source
from taletoon.workbench.runner import (
    AutomaticTaskConflictError,
    AutomaticTaskNotFoundError,
    runner,
)
from taletoon.workbench.serializers import serialize_workbench_task


def _runtime_chat_json(messages: list[dict[str, str]], **kwargs: Any) -> Any:
    """Single injection seam for configured runtime LLM calls and API tests."""
    from taletoon.llm.client import chat_json

    settings = Settings()
    kwargs.setdefault("timeout", settings.llm_timeout_seconds)
    kwargs.setdefault("max_tokens", settings.llm_max_output_tokens)
    return chat_json(messages, temperature=0.2, settings=settings, **kwargs)


router = APIRouter(prefix="/picturebooks", tags=["fairy-tale-comic"])


_FORBIDDEN_TEACHING_FIELDS = frozenset(
    {
        "target_word",
        "target_word_cn",
        "learning_pattern",
        "learning_vocabulary",
        "target_duration_seconds",
        "page_count",
        "primary_learning_word",
        "target_vocabulary",
    }
)


class FairyTaleProjectCreateRequest(BaseModel):
    """童话漫画项目创建请求。只接受童话字段，不接受教学/限制字段。"""

    source_id: str
    age_range: str = "3-5"
    narration_language: str = "en"
    pacing_preference: str = "auto"
    visual_style: str = "preschool storybook"
    visual_style_preset: str = "storybook_illustration_v1"
    character_visual_direction: str = ""
    aspect_ratio: str = "16:9"
    reference_report_id: str | None = None

    @field_validator("visual_style_preset")
    @classmethod
    def _validate_visual_preset(cls, value: str) -> str:
        allowed = {
            "current_3d_cartoon_v1",
            "storybook_illustration_v1",
            "comic_storyboard_v1",
            "european_fairy_tale_comic_v1",
            "storybook_comic_v1",
            "japanese_kids_comic_v1",
        }
        if value not in allowed:
            raise ValueError("不支持的童话画风预设")
        return value

    @field_validator("source_id", "age_range")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空")
        return cleaned

    @field_validator("aspect_ratio")
    @classmethod
    def _landscape_only(cls, value: str) -> str:
        if value != "16:9":
            raise ValueError("童话漫画短片当前只支持横屏 16:9 输出")
        return value

    @model_validator(mode="before")
    @classmethod
    def _reject_teaching_fields(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        offenders = sorted(f for f in _FORBIDDEN_TEACHING_FIELDS if f in values and values[f] not in (None, "", [], {}))
        if offenders:
            raise ValueError(f"童话漫画不支持字段: {', '.join(offenders)}")
        return values


class AutonomousProductionRequest(BaseModel):
    source_id: str
    settings: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1)
    new_production_version: bool = False
    target_page_numbers: list[int] = Field(default_factory=list)
    # Stop after the storyboard for a person to confirm the script; None means SCRIPT_CONFIRMATION.
    confirm_script: bool | None = None


class StoryDraftRequest(BaseModel):
    pacing_preference: str | None = None
    narration_language: str | None = None


class EpisodePlanRequest(BaseModel):
    pacing_preference: str | None = None


class AcceptRequest(BaseModel):
    adaptation_id: str
    plan_hash: str


class VisualVersionCreateRequest(BaseModel):
    adaptation_id: str
    style_preset: str = "european_fairy_tale_comic_v1"
    required_forms: list[dict[str, str]] = Field(default_factory=list)


class VisualVersionApproveRequest(BaseModel):
    adaptation_id: str


class CharacterDesignGenerateRequest(BaseModel):
    character_ids: list[str] = []
    regenerate: bool = False


class ComicPlanRequest(BaseModel):
    adaptation_id: str
    visual_version_id: str


class ComicPageApproveRequest(BaseModel):
    adaptation_id: str
    visual_version_id: str


class ProductionJobRequest(BaseModel):
    variant_id: str | None = None
    episode_no: int | None = None
    config: dict[str, Any] = {}


class AutomaticProductionRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


class AutomaticSeriesProductionRequest(AutomaticProductionRequest):
    chapter_key: str

    @field_validator("chapter_key")
    @classmethod
    def _require_chapter_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("chapter_key 不能为空")
        return value


class AutomaticRetryRequest(BaseModel):
    resume_target: str

    @field_validator("resume_target")
    @classmethod
    def _require_resume_target(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("resume_target 不能为空")
        return value


class DeliveryVariantCreateRequest(BaseModel):
    base_variant_id: str
    config: dict[str, Any] = {}


class PageTurnRecomposeRequest(BaseModel):
    page_turn: dict[str, Any] = Field(default_factory=dict)
    source_chinese_variant_id: str | None = None


class LocalizedSegmentUpdateRequest(BaseModel):
    text: str
    subtitle_text: str


_SEEDED_DATABASES: set[str] = set()


def _seed_sources(session) -> None:
    """Seed the built-in catalog once per database per process, not on every request."""
    key = str(session.get_bind().url)
    if key in _SEEDED_DATABASES:
        return
    seed_public_domain_catalog(session)
    _SEEDED_DATABASES.add(key)


def _resolve_production_source(session, source_id: str):
    source = resolve_story_library_source(session, source_id)
    if source is None:
        raise ValueError(f"未知童话来源: {source_id}")
    item = get_story(session, source_id)
    if item is None:
        raise ValueError(f"未知童话来源: {source_id}")
    source_kind = item.origin_kind if item.system_managed else item.story_type
    return source, source_kind, source.source_version


def _restore_source_context(session, draft, source_id: str, source_version_id: str | None = None):
    """Reattach immutable source context when loading a versioned adaptation."""
    source = resolve_story_library_source(session, source_id, approved_version_id=source_version_id)
    if source is None:
        raise ValueError(f"未知童话来源: {source_id}")
    return draft.model_copy(
        update={
            "source_beats": list(source.source_beats),
            "characters": list(source.characters),
            "story_contract_snapshot": dict(source.story_contract),
        }
    )


def _http_400(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _http_404(detail: str) -> HTTPException:
    return HTTPException(status_code=404, detail=detail)


def _http_409(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def _chapter_visual_version_lock_detail(*, run_id: str, message: str) -> dict[str, Any]:
    detail = {
        "code": "chapter_visual_version_locked",
        "message": "章节视觉版本已锁定，不能迁移",
        "chapter_run_id": run_id,
    }
    if message == "chapter run visual version is locked by produced delivery":
        detail["message"] = "本章已产生交付物，不能迁移视觉版本"
    elif message == "chapter run visual version is locked by production task":
        detail["message"] = "本章存在进行中或已结束的生产任务，不能迁移视觉版本"
    elif message == "chapter run visual version is locked by production node":
        detail["message"] = "本章存在进行中或已结束的生产节点，不能迁移视觉版本"
    else:
        detail["message"] = message
    return detail


def _http_422(detail: Any) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _planning_error_http(plan: Any) -> HTTPException:
    error = getattr(plan, "error", None)
    assert error is not None
    return _http_422(
        {
            "code": error.code,
            "status": plan.status,
            "message": error.message,
            "remediation": error.remediation,
        }
    )


def _quality_gate_error(quality: dict[str, Any], independent_review: Any) -> HTTPException:
    """Return an actionable quality error without exposing duplicate review noise."""
    issues: list[dict[str, Any]] = list(quality.get("issues", []) or [])
    for issue in getattr(independent_review, "issues", []) or []:
        item = issue.model_dump() if hasattr(issue, "model_dump") else dict(issue)
        if not any(existing.get("code") == item.get("code") for existing in issues):
            issues.append(item)
    summaries = []
    for issue in issues[:8]:
        code = str(issue.get("code", "quality.unknown"))
        message = str(issue.get("message", "请查看质量报告"))
        location = []
        for key, label in (("episode_no", "第{}集"), ("frame_no", "第{}镜"), ("beat_id", "节点 {}")):
            if issue.get(key) not in (None, ""):
                location.append(label.format(issue[key]))
        suffix = f"（{'，'.join(location)}）" if location else ""
        summaries.append(f"{code}：{message}{suffix}")
    detail = "故事质量门禁未通过，不能确认生产。"
    if summaries:
        detail += " 请先修复：" + "；".join(summaries)
    return _http_400(detail)


def _picturebook_asset_preview_url(asset: PicturebookAsset) -> str:
    return f"/picturebooks/assets/{asset.asset_id}/file"


def _resolve_safe_picturebook_asset_path(asset: PicturebookAsset) -> Path:
    path = Path(asset.path).resolve()
    root = get_picturebook_output_root().resolve()
    if path != root and root not in path.parents:
        raise _http_404("资产不可访问")
    if not path.exists() or not path.is_file():
        raise _http_404("资产文件不存在")
    return path


def _serialize_chapter_target(target: ChapterContinueTarget) -> dict[str, Any]:
    return target.to_event_payload()


def _automatic_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AutomaticTaskNotFoundError):
        status_code, code = 404, "automatic_task_not_found"
    elif isinstance(exc, AutomaticTaskConflictError):
        status_code, code = 409, "automatic_task_conflict"
    elif isinstance(exc, ValueError):
        message = str(exc)
        status_code = (
            409 if any(marker in message for marker in ("不属于", "不支持继续", "不支持节点", "已过期")) else 400
        )
        code = "automatic_task_conflict" if status_code == 409 else "invalid_automatic_request"
    else:
        status_code, code = 500, "automatic_task_error"
        message = "自动生产任务处理失败，请稍后重试。"
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": str(locals().get("message", exc))},
    )


def _require_providers_ready(*, static_gaps: bool = True) -> None:
    """Refuse to start a production that would stop midway on a provider problem.

    First the free configuration check, then one tiny real request per provider
    (reused for half an hour after it passes); see ``taletoon.provider_check``.
    """
    from taletoon.model_settings.service import production_model_gaps
    from taletoon.provider_check import preflight

    if static_gaps and (gaps := production_model_gaps()):
        raise _http_400("还不能开始制作，缺少以下模型配置（改完 .env 无需重启）：" + "；".join(gaps))
    if failed := preflight():
        raise _http_400(
            "还不能开始制作，模型连接检查没有通过："
            + "；".join(f"{item.label}：{item.message}{item.fix}" for item in failed)
            + "（可以在「设置」页点「检查连接」重新检查）"
        )


def _submit_automatic_production(*, scope: str, series_id: str, chapter_key: str, config: dict[str, Any]) -> dict:
    _require_providers_ready(static_gaps=False)  # the live check reports missing keys too
    try:
        return runner.submit_fairy_tale_automatic_production(
            scope=scope,
            series_id=series_id,
            chapter_key=chapter_key,
            config=config,
        )
    except Exception as exc:  # noqa: BLE001 - normalize this public API boundary
        raise _automatic_http_error(exc) from exc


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
        draft = _restore_source_context(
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


@router.get("/fairy-tale-comic/view", response_class=HTMLResponse, summary="童话漫画短片独立工作台")
def fairy_tale_comic_view() -> HTMLResponse:
    from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page

    return HTMLResponse(render_fairy_tale_comic_page({}))


@router.get("/assets/{asset_id}/file", summary="预览受控绘本资产文件")
def preview_picturebook_asset(asset_id: str) -> FileResponse:
    with session_scope(Settings().database_url) as session:
        asset = session.query(PicturebookAsset).filter_by(asset_id=asset_id).one_or_none()
        if asset is None:
            raise _http_404("资产不存在")
        path = _resolve_safe_picturebook_asset_path(asset)
        from taletoon.picturebook.readable_delivery import download_filename

        name = download_filename(session, asset) or path.name
        return FileResponse(path, media_type=asset.mime_type or "application/octet-stream", filename=name)


@router.get("/fairy-tale-voices", summary="已缓存的童话配音选项")
def list_fairy_tale_voices_route() -> dict[str, list[dict[str, str | bool]]]:
    voices = []
    for language, items in list_fairy_tale_voices().items():
        for item in items:
            voices.append(
                {
                    "voice_id": item["voice_id"],
                    "language": language,
                    "label": item["label"],
                    "preview_available": bool(item["preview_path"]),
                    "preview_url": (
                        f"/picturebooks/fairy-tale-voices/{item['voice_id']}/preview" if item["preview_path"] else ""
                    ),
                }
            )
    return {"voices": voices}


@router.get("/fairy-tale-voices/{voice_id}/preview", summary="试听已缓存的童话配音")
def preview_fairy_tale_voice(voice_id: str) -> FileResponse:
    try:
        path = get_fairy_tale_voice_preview_path(voice_id)
    except VoicePreviewUnavailable as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    media_type = "audio/wav" if path.suffix == ".wav" else "audio/mpeg"
    return FileResponse(path, media_type=media_type, filename=path.name)


@router.get("/fairy-tale-sources", summary="已审核童话故事来源")
def list_sources(
    query: str = Query(default="", max_length=120),
    status: str = Query(default="all"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20),
) -> dict:
    def compact_summary(summary: str, fallback: str) -> str:
        value = " ".join(str(summary or "").split())
        if len(value) <= 140:
            return value or fallback
        return (value[:137].rstrip() + "...") if value else fallback

    if status not in SOURCE_FILTERS:
        raise _http_400("不支持的故事源状态筛选")
    if page_size not in {20, 50, 100}:
        raise _http_400("每页数量只能是 20、50 或 100")
    with session_scope(Settings().database_url) as session:
        _seed_sources(session)
        from taletoon.db.models import StoryLibraryItem

        unavailable: list[dict[str, str]] = []
        sources: list[dict[str, Any]] = []
        projects = session.query(PicturebookProject).filter_by(generation_mode="fairy_tale_comic_v2").all()
        tasks = (
            session.query(WorkbenchTask)
            .filter(
                WorkbenchTask.task_type.in_(
                    ["picturebook_production_job", "picturebook_episode_pipeline", "fairy_tale_comic_episode_pipeline"]
                )
            )
            .all()
        )
        variants = session.query(PicturebookDeliveryVariant).all()
        for item in session.query(StoryLibraryItem).filter_by(status="approved", is_active=True).all():
            try:
                source = resolve_story_library_source(session, item.story_id)
            except ValueError as exc:
                # An old approved record can remain visible in Story Library but
                # cannot enter production until it has a complete source review.
                unavailable.append({"story_id": item.story_id, "reason": str(exc)})
                continue
            if source:
                source_kind = item.origin_kind if item.system_managed else item.story_type
                story_meta = serialize_story(session, item)
                source_payload = {
                    "source_id": source.source_id,
                    "story_key": source.story_key,
                    "title_zh": source.title_zh,
                    "title_en": source.title_en,
                    "source_family": source.source_family,
                    "origin_kind": source_kind,
                    "story_library_id": item.story_id,
                    "aliases": list(source.aliases),
                    "default_edition_label": source.default_edition_label,
                    "match_type": "title_zh",
                    "public_domain_review_status": source.public_domain_review_status.value,
                    "reviewed_at": source.reviewed_at,
                    "review_notes": source.review_notes,
                    "adaptation_policy": source.adaptation_policy,
                    "forbidden_reference_notes": list(source.forbidden_reference_notes),
                    "summary": compact_summary(
                        story_meta.get("summary", "") if story_meta else "", source.adaptation_policy
                    ),
                    "character_count": len(source.characters),
                    "source_beat_count": len(source.source_beats),
                    "production_eligible": bool(story_meta and story_meta.get("production_eligible")),
                    "source_beats": [beat.model_dump() for beat in source.source_beats],
                    "characters": [character.model_dump() for character in source.characters],
                }
                source_projects = [
                    project
                    for project in projects
                    if (project.story_brief or {}).get("source_id") == source.source_id
                    or project.story_library_id == item.story_id
                ]
                sources.append(build_source_summary(source_payload, source_projects, tasks, variants))
        page_payload = list_workbench_sources(sources, query=query, status=status, page=page, page_size=page_size)
        return {
            "sources": page_payload["items"],
            "items": page_payload["items"],
            "page": page_payload["page"],
            "page_size": page_payload["page_size"],
            "total": page_payload["total"],
            "page_count": page_payload["page_count"],
            "has_previous": page_payload["has_previous"],
            "has_next": page_payload["has_next"],
            "query": query,
            "status": status,
            "unavailable_sources": unavailable,
        }


@router.get("/fairy-tale-sources/{source_id}", summary="已审核童话来源详情")
def get_source_detail(source_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        _seed_sources(session)
        try:
            source = resolve_story_library_source(session, source_id)
        except ValueError as exc:
            raise _http_404(str(exc)) from exc
        if source is None:
            raise _http_404(f"未知童话来源: {source_id}")
        story = get_story(session, source_id)
        story_meta = serialize_story(session, story) if story is not None else {}
    if source.public_domain_review_status is not StorySourceReviewStatus.REVIEWED or not source.active:
        raise _http_404("来源未通过审核或已停用")
    return {
        "source": {
            "source_id": source.source_id,
            "story_key": source.story_key,
            "title_zh": source.title_zh,
            "title_en": source.title_en,
            "source_family": source.source_family,
            "source_edition": source.source_edition,
            "source_version": source.source_version,
            "default_edition_label": source.default_edition_label,
            "aliases": source.aliases,
            "source_url": source.source_url,
            "source_attribution": source.source_attribution,
            "reviewed_at": source.reviewed_at,
            "review_notes": source.review_notes,
            "adaptation_policy": source.adaptation_policy,
            "summary": story_meta.get("summary", "") or source.adaptation_policy,
            "production_eligible": bool(story_meta.get("production_eligible", True)),
            "story_contract": source.story_contract,
            "visual_policy": source.visual_policy,
            "source_beats": [beat.model_dump() for beat in source.source_beats],
            "characters": [character.model_dump() for character in source.characters],
        }
    }


@router.get("/fairy-tale-projects", summary="列出可继续的童话漫画项目")
def list_fairy_tale_projects() -> dict:
    """Return only fairy-tale projects so the dedicated workbench can resume them."""
    with session_scope(Settings().database_url) as session:
        projects = (
            session.query(PicturebookProject)
            .filter_by(generation_mode="fairy_tale_comic_v2")
            .order_by(PicturebookProject.updated_at.desc())
            .limit(20)
            .all()
        )
        payload = []
        for project in projects:
            brief = dict(project.story_brief or {})
            latest = get_latest_adaptation(session, project.project_id)
            autonomous_task = next(
                (
                    task
                    for task in session.query(WorkbenchTask)
                    .filter_by(task_type="picturebook_production_job")
                    .order_by(WorkbenchTask.submitted_at.desc())
                    if str((task.input_payload or {}).get("project_id") or "") == project.project_id
                    and bool((task.input_payload or {}).get("autonomous"))
                ),
                None,
            )
            payload.append(
                {
                    "project_id": project.project_id,
                    "title": project.title,
                    "status": project.status,
                    "generation_mode": project.generation_mode,
                    "source_id": brief.get("source_id", ""),
                    "age_range": brief.get("age_range") or project.age_range,
                    "narration_language": brief.get("narration_language", "en"),
                    "pacing_preference": brief.get("pacing_preference", "auto"),
                    "visual_style": brief.get("visual_style", "preschool storybook"),
                    "visual_style_preset": brief.get("visual_style_preset", "storybook_illustration_v1"),
                    "character_visual_direction": brief.get("character_visual_direction", ""),
                    "latest_adaptation_status": latest.status if latest else None,
                    "autonomous_task_id": autonomous_task.task_id if autonomous_task else None,
                    "autonomous_task_status": autonomous_task.status if autonomous_task else None,
                    "updated_at": project.updated_at.isoformat() if project.updated_at else None,
                }
            )
        return {"projects": payload}


@router.get("/fairy-tale-sources/{source_id}/projects", summary="列出故事源下的童话漫画项目")
def list_source_projects(
    source_id: str,
    include_archived: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=5, ge=1, le=100),
) -> dict:
    with session_scope(Settings().database_url) as session:
        projects = (
            session.query(PicturebookProject)
            .filter(
                PicturebookProject.generation_mode == "fairy_tale_comic_v2",
            )
            .all()
        )
        projects = [
            project
            for project in projects
            if (project.story_brief or {}).get("source_id") == source_id or project.story_library_id == source_id
        ]
        if not include_archived:
            projects = [project for project in projects if project.status != ProjectStatus.ARCHIVED.value]
        tasks = session.query(WorkbenchTask).all()
        variants = (
            session.query(PicturebookDeliveryVariant)
            .filter(PicturebookDeliveryVariant.project_id.in_([project.project_id for project in projects] or [""]))
            .all()
        )
        rows = [summarize_project(project, tasks, variants) for project in projects]
        state_rank = {"needs_attention": 0, "in_progress": 1, "completed": 2, "unmade": 3}
        rows.sort(
            key=lambda row: (
                state_rank.get(row["status"], 99),
                -(
                    datetime.fromisoformat(row["recent_activity"]).timestamp()
                    if row["recent_activity"]
                    else float("-inf")
                ),
                row["project_id"],
            )
        )
        total = len(rows)
        selected = rows[offset : offset + limit]
        return {
            "source_id": source_id,
            "projects": selected,
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + limit < total,
        }


@router.post("/fairy-tale-projects/{project_id}/archive", summary="归档童话漫画项目")
def archive_fairy_tale_project(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise _http_404("项目不存在")
        try:
            archive_picturebook_project(session, project)
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"project_id": project.project_id, "status": project.status}


@router.post("/fairy-tale-projects/{project_id}/restore", summary="恢复童话漫画项目")
def restore_fairy_tale_project(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise _http_404("项目不存在")
        try:
            restore_picturebook_project(session, project)
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"project_id": project.project_id, "status": project.status}


@router.delete("/fairy-tale-projects/{project_id}", summary="彻底删除童话漫画项目")
def delete_fairy_tale_project(project_id: str, confirmation_title: str = Query(default="")) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            hard_delete_picturebook_project(session, project_id, confirmation_title)
        except LookupError as exc:
            raise _http_404(str(exc)) from exc
        except PermissionError as exc:
            raise _http_409(str(exc)) from exc
    return {"project_id": project_id, "deleted": True}


@router.get("/fairy-tale-projects/{project_id}/workbench-detail", summary="读取童话漫画项目详情")
def fairy_tale_workbench_detail(project_id: str) -> dict:
    from taletoon.picturebook.readable_delivery import build_readable_delivery_package

    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise _http_404("项目不存在")
        source_id = str((project.story_brief or {}).get("source_id") or project.story_library_id or "")
        siblings = (
            session.query(PicturebookProject)
            .filter(
                PicturebookProject.generation_mode == "fairy_tale_comic_v2",
            )
            .all()
        )
        siblings = [
            item
            for item in siblings
            if (item.story_brief or {}).get("source_id") == source_id or item.story_library_id == source_id
        ]
        tasks = session.query(WorkbenchTask).all()
        variants = session.query(PicturebookDeliveryVariant).all()
        try:
            delivery = build_readable_delivery_package(session, project_id).manifest
        except LookupError:
            delivery = {"languages": {}, "zip_ready": False}
        return {
            "project": summarize_project(project, tasks, variants),
            "other_projects": [
                summarize_project(item, tasks, variants) for item in siblings if item.project_id != project_id
            ],
            "delivery": delivery,
        }


@router.get("/fairy-tale-projects/{project_id}/production-status", summary="读取童话漫画分集生产状态")
def production_status(project_id: str) -> dict:
    """Persisted per-episode status for reopening a confirmed story project."""
    from taletoon.picturebook.comic_panel_service import canonical_comic_pages

    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("尚无分集计划")
        task_rows = (
            session.query(WorkbenchTask)
            .filter(WorkbenchTask.task_type.in_(["picturebook_episode_pipeline", "fairy_tale_comic_episode_pipeline"]))
            .order_by(WorkbenchTask.submitted_at.desc())
            .all()
        )
        pages = session.query(PicturebookPage).filter_by(project_id=project_id).all()
        assets = session.query(PicturebookAsset).filter_by(project_id=project_id).all()
        approved_visual = (
            session.query(FairyTaleVisualVersion)
            .filter_by(project_id=project_id, adaptation_id=latest.adaptation_id, status="approved")
            .order_by(FairyTaleVisualVersion.version_no.desc())
            .first()
        )
        comic_pages = []
        if approved_visual is not None:
            comic_pages = (
                session.query(FairyTaleComicPage).filter_by(visual_version_id=approved_visual.visual_version_id).all()
            )
        rows = []
        db_episodes = (
            session.query(StoryEpisodeRecord)
            .filter_by(adaptation_id=latest.adaptation_id)
            .order_by(StoryEpisodeRecord.episode_no)
            .all()
        )
        effective_pacing_preference = str(latest.pacing_preference or "auto").strip().lower()
        effective_production_scope = (
            "full_story"
            if effective_pacing_preference != "serial"
            and len(db_episodes) == 1
            and bool(db_episodes[0].is_final_episode)
            else "episode"
        )
        for episode in db_episodes:
            episode_pages = [
                page
                for page in pages
                if (page.data or {}).get("fairy_tale_episode_no") == episode.episode_no
                and (page.data or {}).get("adaptation_id") == latest.adaptation_id
            ]
            episode_comic_pages = [page for page in comic_pages if page.episode_id == episode.episode_id]
            episode_comic_pages = canonical_comic_pages(episode_comic_pages)
            page_ids = {page.page_id for page in episode_pages}
            comic_page_ids = {page.comic_page_id for page in episode_comic_pages}
            videos = [
                asset.path
                for asset in assets
                if asset.asset_type == "video"
                and asset.path
                and (
                    asset.page_id in page_ids
                    or (
                        (asset.asset_metadata or {}).get("adaptation_id") == latest.adaptation_id
                        and (asset.asset_metadata or {}).get("episode_id") == episode.episode_id
                    )
                )
            ]
            task = next(
                (
                    row
                    for row in task_rows
                    if (row.input_payload or {}).get("project_id") == project_id
                    and (row.input_payload or {}).get("adaptation_id") == latest.adaptation_id
                    and (row.input_payload or {}).get("episode_no") == episode.episode_no
                ),
                None,
            )
            ready = latest.status == "confirmed"
            if approved_visual is not None:
                ready = bool(episode_comic_pages) and all(page.status == "confirmed" for page in episode_comic_pages)
            rows.append(
                {
                    "episode_no": episode.episode_no,
                    "episode_id": episode.episode_id,
                    "title": episode.title,
                    "frame_count": session.query(StoryboardFrameRecord)
                    .filter_by(episode_id=episode.episode_id)
                    .count(),
                    "page_count": len(episode_pages) + len(episode_comic_pages),
                    "comic_page_count": len(episode_comic_pages),
                    "comic_page_ids": sorted(comic_page_ids),
                    "task": serialize_workbench_task(task) if task else None,
                    "video_paths": videos,
                    "ready": ready,
                }
            )
        visual_versions = (
            session.query(FairyTaleVisualVersion)
            .filter_by(project_id=project_id)
            .order_by(FairyTaleVisualVersion.version_no.desc())
            .all()
        )
        return {
            "project_id": project_id,
            "adaptation_id": latest.adaptation_id,
            "plan_hash": latest.plan_hash,
            "status": latest.status,
            "episodes": rows,
            "effective_pacing_preference": effective_pacing_preference,
            "effective_production_scope": effective_production_scope,
            "visual_versions": [_serialize_visual_version(session, item) for item in visual_versions],
        }


def _serialize_visual_version(session, version: FairyTaleVisualVersion) -> dict:
    sheets = session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
    asset_ids = [asset_id for sheet in sheets for asset_id in (sheet.asset_ids_json or {}).values()]
    assets = (
        {
            asset.asset_id: {
                "asset_id": asset.asset_id,
                "path": asset.path,
                "mime_type": asset.mime_type,
                "preview_url": _picturebook_asset_preview_url(asset),
            }
            for asset in session.query(PicturebookAsset).filter(PicturebookAsset.asset_id.in_(asset_ids)).all()
        }
        if asset_ids
        else {}
    )
    return {
        "visual_version_id": version.visual_version_id,
        "adaptation_id": version.adaptation_id,
        "version_no": version.version_no,
        "style_preset": version.style_preset,
        "status": version.status,
        "parent_visual_version_id": version.parent_visual_version_id,
        "design_spec": version.design_spec_json,
        "approved_at": version.approved_at.isoformat() if version.approved_at else None,
        "character_sheets": [
            {
                "sheet_id": sheet.sheet_id,
                "character_id": sheet.character_id,
                "form_key": sheet.form_key,
                "is_recurring": sheet.is_recurring,
                "status": sheet.status,
                "design_spec": sheet.design_spec_json,
                "asset_ids": sheet.asset_ids_json,
                "assets": {view: assets.get(asset_id) for view, asset_id in (sheet.asset_ids_json or {}).items()},
            }
            for sheet in sheets
        ],
    }


def _serialize_comic_page(session, page: FairyTaleComicPage) -> dict:
    panels = (
        session.query(FairyTaleComicPanel)
        .filter_by(comic_page_id=page.comic_page_id)
        .order_by(FairyTaleComicPanel.panel_no)
        .all()
    )
    audit = dict(page.visual_audit_json or {})
    try:
        from taletoon.picturebook.comic_panel_service import resolve_page_character_contract

        character_contract = resolve_page_character_contract(session, page)
    except ValueError:
        character_contract = {
            "required_character_ids": [],
            "forbidden_character_ids": [],
            "legacy": True,
        }
    visual = session.query(FairyTaleVisualVersion).filter_by(visual_version_id=page.visual_version_id).one_or_none()
    assets = (
        session.query(PicturebookAsset)
        .filter_by(project_id=visual.project_id)
        .order_by(
            PicturebookAsset.created_at.desc(),
            PicturebookAsset.id.desc(),
        )
        .all()
        if visual
        else []
    )
    page_assets = [asset for asset in assets if (asset.asset_metadata or {}).get("comic_page_id") == page.comic_page_id]
    raw_asset = next(
        (asset for asset in page_assets if (asset.asset_metadata or {}).get("asset_role") == "raw_image"),
        None,
    )
    rendered_asset = (
        session.query(PicturebookAsset).filter_by(asset_id=page.image_asset_id).one_or_none()
        if page.image_asset_id
        else None
    )

    def asset_summary(asset: PicturebookAsset | None) -> dict:
        if asset is None:
            return {"asset_id": "", "preview_url": "", "width": 0, "height": 0}
        metadata = asset.asset_metadata or {}
        actual = list(metadata.get("actual_size") or [])
        return {
            "asset_id": asset.asset_id,
            "preview_url": _picturebook_asset_preview_url(asset),
            "width": int(actual[0]) if len(actual) > 0 else 0,
            "height": int(actual[1]) if len(actual) > 1 else 0,
            "path": asset.path,
        }

    image_audit = {
        "status": str(audit.get("status") or "legacy_unverified"),
        "code": str(audit.get("code") or ""),
        "message": str(audit.get("message") or audit.get("provider_error") or ""),
    }
    return {
        "comic_page_id": page.comic_page_id,
        "episode_id": page.episode_id,
        "visual_version_id": page.visual_version_id,
        "page_no": page.page_no,
        "layout_template": page.layout_template,
        "canvas_aspect_ratio": page.canvas_aspect_ratio,
        "panel_aspect_ratio": page.panel_aspect_ratio,
        "prompt_asset_id": page.prompt_asset_id,
        "reference_asset_ids": page.reference_asset_ids_json,
        "visual_audit": page.visual_audit_json,
        "status": page.status,
        "image_asset_id": page.image_asset_id,
        "canvas_contract": audit.get("canvas_contract") or {},
        "required_character_ids": list(character_contract.get("required_character_ids") or []),
        "forbidden_character_ids": list(character_contract.get("forbidden_character_ids") or []),
        "reference_set_hash": str(audit.get("reference_set_hash") or ""),
        "raw_image_asset": asset_summary(raw_asset),
        "rendered_image_asset": asset_summary(rendered_asset),
        "image_audit": image_audit,
        "retry_eligible": bool(page.status == "confirmed" and image_audit["status"] == "failed"),
        "panels": [
            {
                "panel_id": panel.panel_id,
                "panel_no": panel.panel_no,
                "crop_rect": panel.crop_rect_json,
                "character_ids": panel.character_ids_json,
                "action": panel.action,
                "state_snapshot": panel.state_snapshot_json,
                "segments": [
                    {
                        "segment_id": segment.segment_id,
                        "segment_no": segment.segment_no,
                        "subtitle_en": segment.subtitle_en,
                        "subtitle_zh": segment.subtitle_zh,
                        "tts_text_en": segment.tts_text_en,
                        "duration_ms": segment.duration_ms,
                        "subtitle_layout": segment.subtitle_layout_json,
                    }
                    for segment in session.query(FairyTaleNarrativeSegment)
                    .filter_by(panel_id=panel.panel_id)
                    .order_by(FairyTaleNarrativeSegment.segment_no)
                    .all()
                ],
            }
            for panel in panels
        ],
    }


@router.post("/{project_id}/visual-versions", summary="创建童话漫画角色视觉版本")
def create_visual_version_endpoint(project_id: str, request: VisualVersionCreateRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import create_visual_version

    with session_scope(Settings().database_url) as session:
        project = (
            session.query(PicturebookProject)
            .filter_by(project_id=project_id, generation_mode="fairy_tale_comic_v2")
            .one_or_none()
        )
        latest = get_latest_adaptation(session, project_id)
        if project is None:
            raise _http_404("童话漫画项目不存在")
        if latest is None or latest.adaptation_id != request.adaptation_id or latest.status != "confirmed":
            raise _http_409("请先确认最新的完整故事和分镜计划")
        version = create_visual_version(
            session,
            project_id=project_id,
            adaptation_id=latest.adaptation_id,
            characters=list(latest.character_bible_json or []),
            style_preset=request.style_preset,
            required_forms=request.required_forms,
        )
        return {"visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/visual-versions/{visual_version_id}/inherit-assets", summary="继承已有角色设定资产")
def inherit_visual_version_assets(project_id: str, visual_version_id: str) -> dict:
    from taletoon.picturebook.comic_panel_service import inherit_character_design_assets

    with session_scope(Settings().database_url) as session:
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        if version.status == "approved":
            raise _http_409("已确认的视觉版本不能继承资产")
        copied = inherit_character_design_assets(session, visual_version_id)
        return {"copied_sheets": copied, "visual_version": _serialize_visual_version(session, version)}


@router.get("/{project_id}/visual-versions", summary="读取童话漫画角色视觉版本")
def list_visual_versions(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        versions = (
            session.query(FairyTaleVisualVersion)
            .filter_by(project_id=project_id)
            .order_by(FairyTaleVisualVersion.version_no.desc())
            .all()
        )
        return {"visual_versions": [_serialize_visual_version(session, version) for version in versions]}


@router.post("/{project_id}/visual-versions/{visual_version_id}/generate-designs", summary="生成角色三视图设定图")
def generate_character_designs(
    project_id: str, visual_version_id: str, request: CharacterDesignGenerateRequest
) -> dict:
    from taletoon.picturebook.character_design_service import generate_character_design_sheets

    with session_scope(Settings().database_url) as session:
        try:
            summary = generate_character_design_sheets(
                session,
                project_id=project_id,
                visual_version_id=visual_version_id,
                character_ids=request.character_ids or None,
                regenerate=request.regenerate,
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        return {"summary": summary, "visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/visual-versions/{visual_version_id}/approve", summary="确认角色视觉设定")
def approve_visual_version_endpoint(
    project_id: str, visual_version_id: str, request: VisualVersionApproveRequest
) -> dict:
    from taletoon.picturebook.comic_panel_service import approve_visual_version

    with session_scope(Settings().database_url) as session:
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        if version.adaptation_id != request.adaptation_id:
            raise _http_409("视觉版本不属于当前故事版本")
        try:
            version = approve_visual_version(session, visual_version_id)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        return {"visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/comic-page-plan", summary="生成多格漫画页规划")
def create_comic_page_plan(project_id: str, request: ComicPlanRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import create_comic_pages, fill_missing_chinese_subtitles

    with session_scope(Settings().database_url) as session:
        latest = get_latest_adaptation(session, project_id)
        if latest is None or latest.adaptation_id != request.adaptation_id or latest.status != "confirmed":
            raise _http_409("只能为最新确认的故事版本规划漫画页")
        try:

            def translate(frames: list[dict[str, str]]) -> dict:
                result = _runtime_chat_json(
                    [
                        {"role": "system", "content": "你是儿童故事双语编辑。只输出 JSON。"},
                        {
                            "role": "user",
                            "content": "为每条英文旁白写自然、忠实、适合儿童的中文释义。不得省略，不得保留英文。返回 {items:[{frame_id,subtitle_zh}]}："
                            + str(frames),
                        },
                    ]
                )
                return result if isinstance(result, dict) else {}

            fill_missing_chinese_subtitles(session, adaptation_id=request.adaptation_id, translate=translate)
            pages = create_comic_pages(
                session, adaptation_id=request.adaptation_id, visual_version_id=request.visual_version_id
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"comic_pages": [_serialize_comic_page(session, page) for page in pages]}


@router.get("/{project_id}/comic-pages", summary="读取多格漫画页规划")
def list_comic_pages(project_id: str, visual_version_id: str = Query(...)) -> dict:
    from taletoon.picturebook.comic_panel_service import canonical_comic_pages

    with session_scope(Settings().database_url) as session:
        pages = (
            session.query(FairyTaleComicPage)
            .join(
                FairyTaleVisualVersion, FairyTaleVisualVersion.visual_version_id == FairyTaleComicPage.visual_version_id
            )
            .filter(
                FairyTaleVisualVersion.project_id == project_id,
                FairyTaleComicPage.visual_version_id == visual_version_id,
            )
            .order_by(FairyTaleComicPage.episode_id, FairyTaleComicPage.page_no)
            .all()
        )
        grouped: dict[str, list[FairyTaleComicPage]] = {}
        for page in pages:
            grouped.setdefault(page.episode_id, []).append(page)
        pages = [page for episode_pages in grouped.values() for page in canonical_comic_pages(episode_pages)]
        return {"comic_pages": [_serialize_comic_page(session, page) for page in pages]}


@router.post("/{project_id}/comic-pages/{comic_page_id}/approve", summary="确认单张漫画页规划")
def approve_comic_page(project_id: str, comic_page_id: str, request: ComicPageApproveRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import confirm_comic_page

    with session_scope(Settings().database_url) as session:
        page = (
            session.query(FairyTaleComicPage)
            .join(
                FairyTaleVisualVersion, FairyTaleVisualVersion.visual_version_id == FairyTaleComicPage.visual_version_id
            )
            .filter(FairyTaleComicPage.comic_page_id == comic_page_id, FairyTaleVisualVersion.project_id == project_id)
            .one_or_none()
        )
        if page is None:
            raise _http_404("漫画页不存在")
        if page.visual_version_id != request.visual_version_id:
            raise _http_409("漫画页不属于当前视觉版本")
        try:
            page = confirm_comic_page(session, comic_page_id)
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"comic_page": _serialize_comic_page(session, page)}


@router.post("/fairy-tale-projects", summary="创建童话漫画项目")
def create_fairy_tale_project(
    request: FairyTaleProjectCreateRequest,
    *,
    project_id: str | None = None,
) -> dict:
    with session_scope(Settings().database_url) as session:
        _seed_sources(session)
        try:
            source, origin_kind, source_version = _resolve_production_source(session, request.source_id)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        if source.public_domain_review_status is not StorySourceReviewStatus.REVIEWED:
            raise _http_400("来源未通过审核，不能创建童话漫画项目")
        project = PicturebookProject(
            project_id=project_id or f"ft_{__import__('uuid').uuid4().hex[:16]}",
            title=f"童话漫画-{source.title_zh}",
            target_word="",
            target_word_cn="",
            age_range=request.age_range,
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            story_library_id=request.source_id if origin_kind != "builtin" else None,
            story_library_version_id=source_version,
            story_source_kind=origin_kind,
            aspect_ratio=request.aspect_ratio,
            status=ProjectStatus.DRAFT.value,
            story_brief={
                "source_id": request.source_id,
                "source_title_zh": source.title_zh,
                "source_title_en": source.title_en,
                "story_library_id": request.source_id if origin_kind != "builtin" else None,
                "story_library_version_id": source_version,
                "story_source_kind": origin_kind,
                "age_range": request.age_range,
                "narration_language": request.narration_language,
                "pacing_preference": request.pacing_preference,
                "visual_style": request.visual_style,
                "visual_style_preset": request.visual_style_preset,
                "character_visual_direction": request.character_visual_direction,
                "reference_report_id": request.reference_report_id,
            },
            character_bible={"source": "fairy_tale_comic_v2"},
            style_bible={"preset": request.visual_style_preset, "aspect_ratio": request.aspect_ratio},
        )
        session.add(project)
        if origin_kind != "builtin":
            from taletoon.db.models import StoryLibraryProjectLink

            session.add(
                StoryLibraryProjectLink(
                    story_id=request.source_id, version_id=source_version, project_id=project.project_id
                )
            )
        session.flush()
        return {
            "project_id": project.project_id,
            "source_id": request.source_id,
            "project_kind": "fairy_tale_comic_v2",
            "status": project.status,
            "story_library_version_id": source_version,
        }


@router.post("/fairy-tale-projects/autonomous-production", summary="提交双语童话漫画自动生产")
def create_autonomous_fairy_tale_production(request: AutonomousProductionRequest) -> dict:
    from taletoon.picturebook.production_models import normalize_fairy_tale_creative_settings
    from taletoon.picturebook.production_repositories import (
        AutonomousProductionIdempotencyConflictError,
        assert_autonomous_submission_identity,
        find_autonomous_production_task,
        get_autonomous_production_submission,
    )

    try:
        settings = normalize_fairy_tale_creative_settings(request.settings)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc

    canonical_key = request.idempotency_key or (f"fairy-tale-autonomous:{request.source_id}:{settings.config_hash}")
    with session_scope(Settings().database_url) as session:
        submission = get_autonomous_production_submission(
            session,
            idempotency_key=canonical_key,
        )
        if submission is not None:
            try:
                assert_autonomous_submission_identity(
                    submission,
                    source_id=request.source_id,
                    settings_snapshot_hash=settings.config_hash,
                )
            except AutonomousProductionIdempotencyConflictError as exc:
                raise _http_409(str(exc)) from exc
        existing = find_autonomous_production_task(session, idempotency_key=canonical_key)
        if existing is not None:
            payload = dict(existing.input_payload or {})
            return {
                "task_id": existing.task_id,
                "project_id": str(payload.get("project_id") or ""),
                "settings_snapshot_hash": str(payload.get("settings_snapshot_hash") or ""),
            }

    _require_providers_ready()

    project_id = "ft_auto_" + hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:16]
    project_request = FairyTaleProjectCreateRequest(
        source_id=request.source_id,
        pacing_preference=settings.pacing,
        visual_style=settings.visual_style or "preschool storybook",
        visual_style_preset=settings.visual_style_preset,
        character_visual_direction=settings.character_visual_direction,
        aspect_ratio=settings.aspect_ratio,
        reference_report_id=settings.reference_report_id,
    )
    try:
        project = create_fairy_tale_project(project_request, project_id=project_id)
    except IntegrityError:
        with session_scope(Settings().database_url) as session:
            existing_project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if existing_project is None:
                raise
            project_source_id = str(
                (existing_project.story_brief or {}).get("source_id") or existing_project.story_library_id or ""
            )
            if project_source_id != request.source_id:
                raise _http_409("幂等键已用于不同的童话来源") from None
            project = {"project_id": existing_project.project_id}
    try:
        task = runner.submit_fairy_tale_autonomous_job(
            project["project_id"],
            request.source_id,
            settings,
            idempotency_key=canonical_key,
            new_production_version=request.new_production_version,
            target_page_numbers=request.target_page_numbers,
            confirm_script=(
                request.confirm_script if request.confirm_script is not None else Settings().script_confirmation
            ),
        )
    except AutonomousProductionIdempotencyConflictError as exc:
        raise _http_409(str(exc)) from exc
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    return {
        "task_id": task["task_id"],
        "project_id": task["project_id"],
        "settings_snapshot_hash": task["settings_snapshot_hash"],
    }


@router.post("/{project_id}/story-draft", summary="生成完整改编故事草稿")
def story_draft(project_id: str, request: StoryDraftRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        brief = dict(project.story_brief or {})
        source_id = brief.get("source_id", "")
        age_range = brief.get("age_range") or project.age_range or "3-5"
        narration_language = request.narration_language or brief.get("narration_language", "en")
        pacing = request.pacing_preference or brief.get("pacing_preference", "auto")
        try:
            source, _, _ = _resolve_production_source(session, source_id)
            draft = build_adaptation_draft(
                source_id=source_id,
                age_range=age_range,
                narration_language=narration_language,
                pacing_preference=pacing,
                chat_json_fn=_runtime_chat_json,
                allow_preview_fallback=False,
                source_override=source,
            )
            draft = draft.model_copy(update={"source_version_id": source.source_version})
        except FairyTalePlanningError as exc:
            raise _http_422(str(exc)) from exc
        quality = evaluate_adaptation_quality(draft)
        fidelity = evaluate_fidelity(
            dict(source.story_contract),
            {"full_synopsis": draft.full_synopsis, "summary": " ".join(node.summary for node in draft.story_map)},
        )
        fidelity["production_eligible"] = not fidelity["blockers"]
        draft = draft.model_copy(
            update={
                "fidelity_result": fidelity,
                "quality_result": quality,
                "source_beat_coverage": quality["source_beat_coverage"],
            }
        )
        plan_hash = compute_plan_hash(draft)
        record = create_story_adaptation(session, project_id=project_id, draft=draft, plan_hash=plan_hash)
        return {
            "project_id": project_id,
            "adaptation_id": record.adaptation_id,
            "version": record.version,
            "story_map": [n.model_dump() for n in draft.story_map],
            "full_synopsis": draft.full_synopsis,
            "character_bible": [c.model_dump() for c in draft.character_bible],
            "story_contract": draft.story_contract_snapshot,
            "fidelity_result": fidelity,
            "visual_bible": draft.visual_bible,
            "quality_result": quality,
            "source_beat_coverage": quality["source_beat_coverage"],
            "plan_hash": plan_hash,
        }


@router.post("/{project_id}/episode-plan", summary="生成自动分集与分镜草稿")
def episode_plan(project_id: str, request: EpisodePlanRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("请先生成故事草稿")
        project_source_id = dict(project.story_brief or {}).get("source_id", "")
        source_id = str(latest.source_id or project_source_id)
        draft = _restore_source_context(
            session, serialize_adaptation(latest, session=session), source_id, latest.source_version_id
        )
        pacing = request.pacing_preference or draft.pacing_preference or "auto"
        try:
            plan = build_episode_plan(
                draft, pacing_preference=pacing, chat_json_fn=_runtime_chat_json, allow_preview_fallback=False
            )
        except FairyTalePlanningError as exc:
            raise _http_422(str(exc)) from exc
        if plan.error is not None:
            raise _planning_error_http(plan)
        quality = evaluate_adaptation_quality(plan)
        independent_review = review_plan(plan)
        contract_review = review_plan_contract(plan)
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
        costs = estimate_costs(plan)
        return {
            "project_id": project_id,
            "adaptation_id": record.adaptation_id,
            "version": record.version,
            "plan_hash": plan_hash,
            "episodes": [
                {
                    "episode_no": ep.episode_no,
                    "title": ep.title,
                    "start_story_beat_id": ep.start_story_beat_id,
                    "end_story_beat_id": ep.end_story_beat_id,
                    "summary": ep.summary,
                    "ending_type": ep.ending_type.value,
                    "is_final_episode": ep.is_final_episode,
                    "estimated_duration_seconds": ep.estimated_duration_seconds,
                    "estimated_image_count": ep.estimated_image_count,
                    "frame_count": len(ep.frames),
                    "episode_hash": ep.episode_hash,
                }
                for ep in plan.episodes
            ],
            "quality_result": quality,
            "review_result": independent_review.model_dump(),
            "cost_estimate": costs,
        }


@router.post("/{project_id}/episode-plan-task", summary="异步生成自动分集与分镜草稿")
def episode_plan_task(project_id: str, request: EpisodePlanRequest) -> dict:
    """Submit planning work to the shared task center instead of holding HTTP open."""
    try:
        return runner.submit_fairy_tale_episode_plan(
            project_id=project_id,
            pacing_preference=request.pacing_preference,
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/storyboard", summary="读取已保存的故事、剧集与分镜版本")
def get_storyboard(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("尚无故事草稿")
        draft = _restore_source_context(
            session,
            serialize_adaptation(latest, session=session),
            dict(project.story_brief or {}).get("source_id", ""),
            latest.source_version_id,
        )
        return {
            "project_id": project_id,
            "adaptation_id": latest.adaptation_id,
            "version": latest.version,
            "status": latest.status,
            "plan_hash": latest.plan_hash,
            "story_map": [n.model_dump() for n in draft.story_map],
            "story_contract": draft.story_contract_snapshot,
            "fidelity_result": draft.fidelity_result,
            "visual_bible": draft.visual_bible,
            "generation_diagnostics": draft.generation_diagnostics,
            "source_beat_coverage": draft.source_beat_coverage,
            "quality_result": draft.quality_result,
            "episodes": [
                {
                    "episode_no": ep.episode_no,
                    "title": ep.title,
                    "start_story_beat_id": ep.start_story_beat_id,
                    "end_story_beat_id": ep.end_story_beat_id,
                    "summary": ep.summary,
                    "ending_type": ep.ending_type.value,
                    "is_final_episode": ep.is_final_episode,
                    "frames": [f.model_dump() for f in ep.frames],
                }
                for ep in draft.episodes
            ],
        }


@router.post("/{project_id}/storyboard/accept", summary="确认指定故事/分镜计划版本")
def accept_storyboard(project_id: str, request: AcceptRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("尚无故事草稿，不能确认")
        if latest.adaptation_id != request.adaptation_id:
            raise _http_409("adaptation_id 不是最新版本，请刷新后确认")
        if is_plan_stale(session, project_id, request.plan_hash):
            raise _http_409("计划已过期，请基于最新版本重新确认")
        # quality gate: blocked plans cannot be confirmed
        project_source_id = dict(project.story_brief or {}).get("source_id", "")
        source_id = str(latest.source_id or project_source_id)
        draft = _restore_source_context(
            session,
            serialize_adaptation(latest, session=session),
            source_id,
            latest.source_version_id,
        )
        if draft.fidelity_result and not draft.fidelity_result.get("production_eligible"):
            raise _http_400("来源忠实性门禁未通过，不能确认生产")
        quality = evaluate_adaptation_quality(draft)
        independent_review = review_plan(draft)
        if quality["blocked"] or independent_review.blocked:
            raise _quality_gate_error(quality, independent_review)
        confirmed = confirm_adaptation(session, latest.adaptation_id, quality_result=quality)
        project.status = ProjectStatus.PLANNED.value
        session.flush()
        return {
            "project_id": project_id,
            "adaptation_id": confirmed.adaptation_id,
            "version": confirmed.version,
            "status": confirmed.status,
            "plan_hash": confirmed.plan_hash,
        }


def _production_task_for_project(project_id: str, task_id: str) -> dict:
    task = runner.get_task(task_id)
    if task is None:
        raise _http_404("生产任务不存在")
    input_summary = task.get("input_summary") or {}
    if str(input_summary.get("project_id") or "") != project_id:
        raise _http_404("生产任务不存在")
    return task


@router.post("/{project_id}/production-jobs", summary="提交童话漫画自动生产任务")
def create_production_job(project_id: str, request: ProductionJobRequest) -> dict:
    from taletoon.picturebook.production_models import ProductionConfigSnapshot
    from taletoon.picturebook.production_repositories import create_delivery_variant as persist_variant
    from taletoon.picturebook.production_repositories import get_delivery_variant

    try:
        with session_scope(Settings().database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            if request.variant_id:
                variant = get_delivery_variant(session, request.variant_id)
                if variant is None or variant.project_id != project_id:
                    raise ValueError("交付版本不存在或不属于该项目")
            else:
                snapshot = ProductionConfigSnapshot.from_project(project, language="en", payload=request.config)
                variant = persist_variant(session, project_id, None, "en", snapshot)
            variant_id = variant.delivery_variant_id
        return runner.submit_picturebook_production_job(project_id, variant_id, request.episode_no)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/production-jobs/{job_id}", summary="查询童话漫画生产任务")
def get_production_job(project_id: str, job_id: str) -> dict:
    return _production_task_for_project(project_id, job_id)


@router.post("/{project_id}/production-jobs/{job_id}/pause", summary="暂停童话漫画生产任务")
def pause_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    result = runner.pause_picturebook_production_job(job_id)
    if result is None:
        raise _http_404("生产任务不存在")
    return result


@router.post("/{project_id}/production-jobs/{job_id}/resume", summary="恢复童话漫画生产任务")
def resume_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    try:
        result = runner.resume_picturebook_production_job(job_id)
    except ValueError as exc:
        raise _http_409(str(exc)) from exc
    return result or _http_404("生产任务不存在")


@router.post("/{project_id}/production-jobs/{job_id}/cancel", summary="取消童话漫画生产任务")
def cancel_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    result = runner.cancel_picturebook_production_job(job_id)
    if result is None:
        raise _http_404("生产任务不存在")
    return result


@router.post("/{project_id}/production-jobs/{job_id}/retry-failed", summary="重试童话漫画失败节点")
def retry_failed_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    try:
        result = runner.retry_picturebook_production_job(job_id)
    except ValueError as exc:
        raise _http_409(str(exc)) from exc
    return result or _http_404("生产任务不存在")


@router.get("/{project_id}/delivery-variants", summary="列出童话漫画交付版本")
def list_delivery_variants(project_id: str) -> dict:
    from taletoon.db.models import PicturebookDeliveryVariant

    with session_scope(Settings().database_url) as session:
        rows = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(project_id=project_id)
            .order_by(PicturebookDeliveryVariant.id.asc())
            .all()
        )
        return {"project_id": project_id, "variants": [_serialize_delivery_variant(row) for row in rows]}


@router.post("/{project_id}/delivery-variants", summary="创建中文童话漫画交付版本")
def create_delivery_variant_route(project_id: str, request: DeliveryVariantCreateRequest) -> dict:
    from taletoon.picturebook.delivery_variants import build_asset_reuse_manifest, create_delivery_variant
    from taletoon.picturebook.production_models import ProductionConfigSnapshot

    try:
        with session_scope(Settings().database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            snapshot = ProductionConfigSnapshot.from_project(project, language="zh", payload=request.config)
            variant = create_delivery_variant(session, project_id, request.base_variant_id, "zh", snapshot)
            manifest = build_asset_reuse_manifest(session, request.base_variant_id, variant.delivery_variant_id)
            return _serialize_delivery_variant(variant) | {"asset_reuse_manifest": manifest}
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/delivery-variants/{variant_id}", summary="查询童话漫画交付版本")
def get_delivery_variant_route(project_id: str, variant_id: str) -> dict:
    from taletoon.db.models import PicturebookDeliveryVariant, PicturebookLocalizedSegment

    with session_scope(Settings().database_url) as session:
        variant = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(project_id=project_id, delivery_variant_id=variant_id)
            .one_or_none()
        )
        if variant is None:
            raise _http_404("交付版本不存在")
        payload = _serialize_delivery_variant(variant)
        payload["segments"] = [
            {
                "segment_id": row.segment_id,
                "source_segment_id": row.source_segment_id,
                "page_id": row.page_id,
                "sequence_no": row.sequence_no,
                "text": row.text,
                "subtitle_text": row.subtitle_text,
                "duration_ms": row.duration_ms,
                "status": row.status,
            }
            for row in session.query(PicturebookLocalizedSegment)
            .filter_by(delivery_variant_id=variant_id)
            .order_by(PicturebookLocalizedSegment.sequence_no.asc())
            .all()
        ]
        return payload


@router.post(
    "/{project_id}/delivery-variants/{variant_id}/recompose",
    summary="复用媒体重新合成童话漫画翻页视频",
)
def recompose_delivery_variant_with_page_turn(
    project_id: str,
    variant_id: str,
    request: PageTurnRecomposeRequest,
) -> dict:
    try:
        return runner.submit_fairy_tale_page_turn_recompose_job(
            project_id=project_id,
            source_english_variant_id=variant_id,
            page_turn=request.page_turn,
            source_chinese_variant_id=request.source_chinese_variant_id,
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.patch("/{project_id}/delivery-variants/{variant_id}/segments/{segment_id}", summary="编辑中文童话漫画台词")
def update_delivery_segment(
    project_id: str, variant_id: str, segment_id: str, request: LocalizedSegmentUpdateRequest
) -> dict:
    from taletoon.picturebook.delivery_variants import update_localized_segment

    try:
        with session_scope(Settings().database_url) as session:
            variant = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if variant is None:
                raise ValueError("项目不存在")
            row = update_localized_segment(session, variant_id, segment_id, request.text, request.subtitle_text)
            return {
                "segment_id": row.segment_id,
                "text": row.text,
                "subtitle_text": row.subtitle_text,
                "status": row.status,
            }
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/generate-tts", summary="生成交付版本配音")
def generate_delivery_tts(project_id: str, variant_id: str) -> dict:
    try:
        return runner.submit_picturebook_production_job(
            project_id,
            variant_id,
            production_stage="tts",
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/compose", summary="合成交付版本视频")
def compose_delivery_variant(project_id: str, variant_id: str) -> dict:
    try:
        return runner.submit_picturebook_production_job(
            project_id,
            variant_id,
            production_stage="compose",
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


def _serialize_delivery_variant(row) -> dict:
    return {
        "delivery_variant_id": row.delivery_variant_id,
        "project_id": row.project_id,
        "base_variant_id": row.base_variant_id,
        "language": row.language,
        "status": row.status,
        "script_version": row.script_version,
        "config_hash": row.config_hash,
        "config_snapshot": row.production_config_snapshot_json,
        "asset_reuse_policy": row.asset_reuse_policy_json,
        "output_manifest": row.output_manifest_json,
    }


@router.get("/{project_id}/readable-delivery", summary="生成并读取可读童话交付包")
def readable_delivery_manifest(project_id: str) -> dict:
    from taletoon.picturebook.readable_delivery import build_readable_delivery_package

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            payload = dict(package.manifest)
            payload["zip_url"] = f"/picturebooks/{project_id}/readable-delivery.zip"
            delivery_set = dict(payload.get("delivery_set") or {})
            for episode in delivery_set.get("episodes") or []:
                episode_no = episode["episode_no"]
                artifacts = dict(episode.get("artifacts") or {})
                urls = {
                    "english_video": ("en", "plain_video"),
                    "chinese_video": ("zh", "plain_video"),
                    "english_subtitle": ("en", "subtitle"),
                    "chinese_subtitle": ("zh", "subtitle"),
                }
                for artifact_key, (language, kind) in urls.items():
                    if artifact_key in artifacts:
                        episode[f"{artifact_key}_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/{kind}?episode_no={episode_no}"
                        )
            for language, data in payload["languages"].items():
                if language == "zh" and data.get("cover"):
                    data["cover_url"] = f"/picturebooks/{project_id}/readable-delivery/zh/cover"
                for episode in data["episodes"]:
                    if episode["ready"]:
                        episode["video_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/video?episode_no={episode['episode_no']}"
                        )
                        episode["subtitle_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/subtitle?episode_no={episode['episode_no']}"
                        )
            return payload
    except LookupError as exc:
        raise _http_404(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/narration-revisions/import-srt", summary="导入旁白 SRT 修订")
async def import_narration_revision_srt(
    project_id: str,
    variant_id: str,
    srt_file: UploadFile = File(...),
    speed: float = Form(1.05),
) -> dict:
    from taletoon.picturebook.fairy_tale_intro_package import build_channel_intro_text
    from taletoon.picturebook.narration_revisions import import_chinese_srt_revision
    from taletoon.picturebook.production_repositories import create_revision_delivery_variant

    content = (await srt_file.read()).decode("utf-8-sig")
    try:
        with session_scope(Settings().database_url) as session:
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=variant_id, project_id=project_id, language="zh")
                .one_or_none()
            )
            if variant is None:
                raise ValueError("中文历史交付版本不存在")
            project = get_picturebook_project(session, project_id)
            if project is None:
                raise ValueError("绘本项目不存在")
            episode = (
                session.query(StoryEpisodeRecord)
                .filter_by(
                    adaptation_id=session.query(FairyTaleVisualVersion.adaptation_id)
                    .filter_by(project_id=project_id, status="approved")
                    .scalar(),
                    status="confirmed",
                    episode_no=1,
                )
                .one_or_none()
            )
            if episode is None:
                raise ValueError("没有可映射的已确认第 1 集")
            revision = import_chinese_srt_revision(
                session,
                project_id=project_id,
                source_delivery_variant_id=variant_id,
                episode_id=episode.episode_id,
                locked_intro=build_channel_intro_text(project.title),
                speed=speed,
                srt_content=content,
            )
            delivery = create_revision_delivery_variant(
                session,
                source_variant_id=variant_id,
                narration_revision_id=revision.narration_revision_id,
            )
            session.commit()
            task = runner.submit_picturebook_production_job(
                project_id=project_id,
                variant_id=delivery.delivery_variant_id,
                episode_no=episode.episode_no,
                production_stage="tts",
            )
            return {
                "narration_revision_id": revision.narration_revision_id,
                "delivery_variant_id": delivery.delivery_variant_id,
                "task": task,
                "status": "queued",
            }
    except UnicodeDecodeError as exc:
        raise _http_400("SRT 必须使用 UTF-8 编码") from exc
    except ValueError as exc:
        raise _http_422(str(exc)) from exc


@router.get("/{project_id}/readable-delivery/{language}/{kind}", summary="下载童话 MP4 或 SRT")
def download_readable_delivery_file(
    project_id: str,
    language: str,
    kind: str,
    episode_no: int = Query(default=1, ge=1),
) -> FileResponse:
    from taletoon.picturebook.readable_delivery import build_readable_delivery_package, get_delivery_file

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            path = get_delivery_file(package, language, kind, episode_no)
    except LookupError as exc:
        raise _http_404(str(exc)) from exc
    except RuntimeError as exc:
        raise _http_409(str(exc)) from exc
    media_type = (
        "video/mp4"
        if kind in {"video", "plain_video", "captioned_video"}
        else "image/jpeg"
        if kind == "cover"
        else "application/x-subrip"
    )
    return FileResponse(path, media_type=media_type, filename=path.name)


@router.get("/{project_id}/readable-delivery.zip", summary="下载童话全部 MP4 和 SRT")
def download_readable_delivery_zip(project_id: str) -> FileResponse:
    from taletoon.picturebook.readable_delivery import build_delivery_zip, build_readable_delivery_package

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            zip_path = build_delivery_zip(package)
    except LookupError as exc:
        raise _http_404(str(exc)) from exc
    except RuntimeError as exc:
        raise _http_409(str(exc)) from exc
    return FileResponse(zip_path, media_type="application/zip", filename=zip_path.name)


__all__ = ["router"]
