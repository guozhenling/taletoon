"""Shared request models, HTTP helpers and provider gates for the fairy-tale API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from taletoon.config import Settings
from taletoon.db.models import (
    PicturebookAsset,
)
from taletoon.picturebook.series_production import (
    ChapterContinueTarget,
)
from taletoon.picturebook.storage import get_picturebook_output_root
from taletoon.story_library.repositories import get_story
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.source_resolver import resolve_story_library_source
from taletoon.workbench.runner import (
    AutomaticTaskConflictError,
    AutomaticTaskNotFoundError,
    runner,
)


def _runtime_chat_json(messages: list[dict[str, str]], **kwargs: Any) -> Any:
    """Single injection seam for configured runtime LLM calls and API tests."""
    from taletoon.llm.client import chat_json

    settings = Settings()
    kwargs.setdefault("timeout", settings.llm_timeout_seconds)
    kwargs.setdefault("max_tokens", settings.llm_max_output_tokens)
    return chat_json(messages, temperature=0.2, settings=settings, **kwargs)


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


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes
