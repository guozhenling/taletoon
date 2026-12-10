"""Picture-book / comic validation and summary helpers used by several task families."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from taletoon.db.models import PicturebookProject
from taletoon.workbench.errors import PicturebookStageError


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


def _normalize_picturebook_production_scope(production_scope: str | None) -> str:
    scope = (production_scope or "episode").strip().lower()
    if scope not in {"episode", "full_story"}:
        raise ValueError("production_scope 只支持 episode 或 full_story")
    return scope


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
