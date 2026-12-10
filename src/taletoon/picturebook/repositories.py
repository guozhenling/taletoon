from __future__ import annotations

from datetime import UTC, datetime
import time
from typing import Any
import uuid

from sqlalchemy.exc import OperationalError

from taletoon.db.base import Base
from taletoon.db.models import PicturebookAsset, PicturebookPage, PicturebookProject, WorkbenchTask, WorkbenchTaskEvent
from taletoon.picturebook.schemas import (
    AssetType,
    PageStatus,
    PicturebookCreateRequest,
    PicturebookPageDraft,
    ProjectStatus,
)
from taletoon.picturebook.storage import remove_project_dir


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _build_story_brief(request: PicturebookCreateRequest) -> dict[str, Any]:
    return {
        "topic_name": request.topic_name,
        "topic_brief": request.topic_brief,
        "primary_learning_word": request.primary_learning_word,
        "target_vocabulary": request.target_vocabulary,
        "target_duration_seconds": request.target_duration_seconds,
    }


def _effective_target_word(request) -> str:
    if request.generation_mode == "story_narrative_v1" and request.primary_learning_word:
        return request.primary_learning_word
    if request.generation_mode == "simple_theme_v1":
        if request.primary_learning_word:
            return request.primary_learning_word
        if request.target_vocabulary:
            return request.target_vocabulary[0]
    return request.target_word


def create_picturebook_project(session, request: PicturebookCreateRequest) -> PicturebookProject:
    project = PicturebookProject(
        project_id=_id("pb"),
        title=request.title,
        target_word=_effective_target_word(request),
        target_word_cn=request.target_word_cn,
        age_range=request.age_range,
        template_id=request.template_id,
        generation_mode=request.generation_mode,
        story_template_id=request.story_template_id,
        story_template_version="v1" if request.story_template_id else None,
        source_type=request.source_type.value,
        source_ref_id=request.source_ref_id,
        source_report_ids=request.source_local_video_run_ids,
        primary_source_report_id=request.primary_source_local_video_run_id,
        aspect_ratio=request.aspect_ratio,
        status=ProjectStatus.DRAFT.value,
        story_brief=_build_story_brief(request),
        continuity_bible={},
        settings={
            "page_count": request.page_count,
            "subtitle_style": request.subtitle_style or None,
            "story_template_id": request.story_template_id,
            "custom_story_brief": request.custom_story_brief,
            "learning_pattern": request.learning_pattern,
            "learning_vocabulary": request.learning_vocabulary,
        },
    )
    session.add(project)
    session.flush()
    return project


def get_picturebook_project(session, project_id: str) -> PicturebookProject | None:
    return session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()


def list_picturebook_projects(
    session, limit: int = 20, offset: int = 0, generation_modes: list[str] | None = None
) -> list[PicturebookProject]:
    query = session.query(PicturebookProject).filter(PicturebookProject.status != ProjectStatus.ARCHIVED.value)
    if generation_modes:
        query = query.filter(PicturebookProject.generation_mode.in_(generation_modes))
    return (
        query.order_by(PicturebookProject.updated_at.desc(), PicturebookProject.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


def update_picturebook_project(session, project: PicturebookProject, fields: dict[str, Any]) -> PicturebookProject:
    for key, value in fields.items():
        if value is not None and hasattr(project, key):
            setattr(project, key, value)
    project.updated_at = datetime.now(UTC)
    session.flush()
    return project


def archive_picturebook_project(session, project: PicturebookProject) -> PicturebookProject:
    settings = dict(project.settings or {})
    settings.setdefault("status_before_archive", project.status)
    project.settings = settings
    project.status = ProjectStatus.ARCHIVED.value
    project.updated_at = datetime.now(UTC)
    session.flush()
    return project


def restore_picturebook_project(session, project: PicturebookProject) -> PicturebookProject:
    if project.status != ProjectStatus.ARCHIVED.value:
        raise ValueError("项目不是已归档状态")
    settings = dict(project.settings or {})
    previous = settings.pop("status_before_archive", ProjectStatus.DRAFT.value)
    project.settings = settings
    project.status = previous if previous != ProjectStatus.ARCHIVED.value else ProjectStatus.DRAFT.value
    project.updated_at = datetime.now(UTC)
    session.flush()
    return project


def hard_delete_picturebook_project(session, project_id: str, confirmation_title: str) -> None:
    project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
    if project is None:
        raise LookupError("项目不存在")
    if confirmation_title != project.title:
        raise PermissionError("请输入完整项目标题确认删除")

    task_ids = [
        task.task_id
        for task in session.query(WorkbenchTask).all()
        if str((task.input_payload or {}).get("project_id") or "") == project_id
    ]
    if task_ids:
        session.query(WorkbenchTaskEvent).filter(WorkbenchTaskEvent.task_id.in_(task_ids)).delete(
            synchronize_session=False
        )
    session.query(WorkbenchTask).filter(WorkbenchTask.task_id.in_(task_ids)).delete(synchronize_session=False)
    for mapper in list(Base.registry.mappers):
        model = mapper.class_
        if model is PicturebookProject or not hasattr(model, "project_id"):
            continue
        session.query(model).filter(model.project_id == project_id).delete(synchronize_session=False)
    session.delete(project)
    session.flush()
    remove_project_dir(project_id)


def replace_picturebook_pages(
    session,
    project: PicturebookProject,
    pages: list[PicturebookPageDraft],
) -> list[PicturebookPage]:
    session.query(PicturebookPage).filter_by(project_id=project.project_id).delete()
    created: list[PicturebookPage] = []
    for page in pages:
        row = PicturebookPage(
            page_id=_id("pg"),
            project_id=project.project_id,
            page_no=page.page_no,
            time_range=page.time_range,
            learning_goal=page.learning_goal,
            english_sentence=page.english_sentence,
            chinese_gloss=page.chinese_gloss,
            tts_text=page.tts_text,
            visual_prompt=page.visual_prompt,
            camera_prompt=page.camera_prompt,
            action_prompt=page.action_prompt,
            negative_prompt=page.negative_prompt,
            subtitle_position=page.subtitle_position,
            status=PageStatus.PLANNED.value,
            data=page.data,
        )
        session.add(row)
        created.append(row)
    project.status = ProjectStatus.PLANNED.value
    project.updated_at = datetime.now(UTC)
    session.flush()
    return created


def get_picturebook_page(session, page_id: str) -> PicturebookPage | None:
    return session.query(PicturebookPage).filter_by(page_id=page_id).one_or_none()


def list_picturebook_pages(session, project_id: str) -> list[PicturebookPage]:
    return (
        session.query(PicturebookPage)
        .filter_by(project_id=project_id)
        .order_by(PicturebookPage.page_no.asc(), PicturebookPage.id.asc())
        .all()
    )


def update_picturebook_page(session, page: PicturebookPage, fields: dict[str, Any]) -> PicturebookPage:
    for key, value in fields.items():
        if value is not None and hasattr(page, key):
            setattr(page, key, value)
    page.updated_at = datetime.now(UTC)
    session.flush()
    return page


def create_picturebook_asset(
    session,
    *,
    project_id: str,
    asset_type: AssetType | str,
    path: str,
    page_id: str | None = None,
    mime_type: str = "application/octet-stream",
    provider: str | None = None,
    model_name: str | None = None,
    prompt: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> PicturebookAsset:
    for attempt in range(3):
        row = PicturebookAsset(
            asset_id=_id("pa"),
            project_id=project_id,
            page_id=page_id,
            asset_type=asset_type.value if isinstance(asset_type, AssetType) else asset_type,
            path=path,
            mime_type=mime_type,
            provider=provider,
            model_name=model_name,
            prompt=prompt,
            asset_metadata=metadata or {},
        )
        session.add(row)
        try:
            session.flush()
            return row
        except OperationalError as exc:
            message = str(exc).lower()
            if session.get_bind().dialect.name != "sqlite" or "database is locked" not in message or attempt == 2:
                raise
            session.rollback()
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError("asset persistence retry exhausted")


def list_picturebook_assets(session, project_id: str, page_id: str | None = None) -> list[PicturebookAsset]:
    query = session.query(PicturebookAsset).filter_by(project_id=project_id)
    if page_id is not None:
        query = query.filter_by(page_id=page_id)
    return query.order_by(PicturebookAsset.created_at.asc(), PicturebookAsset.id.asc()).all()


def latest_asset(
    session,
    *,
    project_id: str,
    page_id: str | None,
    asset_type: AssetType | str,
) -> PicturebookAsset | None:
    return (
        session.query(PicturebookAsset)
        .filter_by(
            project_id=project_id,
            page_id=page_id,
            asset_type=asset_type.value if isinstance(asset_type, AssetType) else asset_type,
        )
        .order_by(PicturebookAsset.created_at.desc(), PicturebookAsset.id.desc())
        .first()
    )


def serialize_project(row: PicturebookProject) -> dict:
    return {
        "project_id": row.project_id,
        "title": row.title,
        "target_word": row.target_word,
        "target_word_cn": row.target_word_cn,
        "age_range": row.age_range,
        "template_id": row.template_id,
        "generation_mode": getattr(row, "generation_mode", None) or "legacy",
        "story_template_id": getattr(row, "story_template_id", None),
        "story_template_version": getattr(row, "story_template_version", None),
        "story_plan_version": getattr(row, "story_plan_version", None),
        "story_plan_hash": getattr(row, "story_plan_hash", None),
        "story_adaptation_json": dict(getattr(row, "story_adaptation_json", None) or {}),
        "source_type": row.source_type,
        "source_ref_id": row.source_ref_id,
        "source_report_ids": list(getattr(row, "source_report_ids", None) or []),
        "primary_source_report_id": getattr(row, "primary_source_report_id", None),
        "aspect_ratio": row.aspect_ratio,
        "status": row.status,
        "story_brief": dict(getattr(row, "story_brief", None) or {}),
        "continuity_bible": dict(getattr(row, "continuity_bible", None) or {}),
        "character_bible": row.character_bible or {},
        "style_bible": row.style_bible or {},
        "safety_rules": row.safety_rules or {},
        "settings": row.settings or {},
        "report_path": row.report_path,
        "final_video_path": row.final_video_path,
        "asset_bundle_path": row.asset_bundle_path,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def serialize_page(row: PicturebookPage) -> dict:
    return {
        "page_id": row.page_id,
        "project_id": row.project_id,
        "page_no": row.page_no,
        "time_range": row.time_range,
        "learning_goal": row.learning_goal,
        "english_sentence": row.english_sentence,
        "chinese_gloss": row.chinese_gloss,
        "tts_text": row.tts_text,
        "visual_prompt": row.visual_prompt,
        "camera_prompt": row.camera_prompt,
        "action_prompt": row.action_prompt,
        "negative_prompt": row.negative_prompt,
        "subtitle_position": row.subtitle_position,
        "image_asset_id": row.image_asset_id,
        "audio_asset_id": row.audio_asset_id,
        "duration_ms": row.duration_ms,
        "status": row.status,
        "data": row.data or {},
    }


def serialize_asset(row: PicturebookAsset) -> dict:
    return {
        "asset_id": row.asset_id,
        "project_id": row.project_id,
        "page_id": row.page_id,
        "asset_type": row.asset_type,
        "path": row.path,
        "public_url": row.public_url,
        "mime_type": row.mime_type,
        "provider": row.provider,
        "model_name": row.model_name,
        "prompt": row.prompt,
        "metadata": row.asset_metadata or {},
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
