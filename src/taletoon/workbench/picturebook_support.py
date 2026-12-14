"""Picture-book / comic validation and summary helpers used by several task families."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session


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
