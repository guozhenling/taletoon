"""Story sources, voices, projects, asset previews and per-project status."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from taletoon.api.fairy_tale.common import (
    _http_400,
    _http_404,
    _http_409,
    _resolve_safe_picturebook_asset_path,
    _seed_sources,
)
from taletoon.api.fairy_tale.visual import (
    _serialize_visual_version,
)
from taletoon.config import Settings
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookPage,
    PicturebookProject,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.downloads import deliver
from taletoon.picturebook.fairy_tale_models import StorySourceReviewStatus
from taletoon.picturebook.fairy_tale_repositories import (
    get_latest_adaptation,
)
from taletoon.picturebook.fairy_tale_workbench import (
    SOURCE_FILTERS,
    build_source_summary,
    list_workbench_sources,
    summarize_project,
)
from taletoon.picturebook.repositories import (
    archive_picturebook_project,
    get_picturebook_project,
    hard_delete_picturebook_project,
    restore_picturebook_project,
)
from taletoon.picturebook.schemas import ProjectStatus
from taletoon.picturebook.voice_catalog import (
    VoicePreviewUnavailable,
    get_fairy_tale_voice_preview_path,
    list_fairy_tale_voices,
)
from taletoon.story_library.repositories import get_story, serialize_story
from taletoon.story_library.source_resolver import resolve_story_library_source
from taletoon.workbench.serializers import serialize_workbench_task

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


@router.get("/fairy-tale-comic/view", response_class=HTMLResponse, summary="童话漫画短片独立工作台")
def fairy_tale_comic_view() -> HTMLResponse:
    from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page

    return HTMLResponse(render_fairy_tale_comic_page({}))


@router.get("/assets/{asset_id}/file", summary="预览受控绘本资产文件")
@router.post("/assets/{asset_id}/file", summary="把成片或字幕存到 VIDEO_DOWNLOAD_DIR")
def preview_picturebook_asset(request: Request, asset_id: str) -> Response:
    with session_scope(Settings().database_url) as session:
        asset = session.query(PicturebookAsset).filter_by(asset_id=asset_id).one_or_none()
        if asset is None:
            raise _http_404("资产不存在")
        path = _resolve_safe_picturebook_asset_path(asset)
        from taletoon.picturebook.readable_delivery import download_filename, story_folder

        return deliver(
            request,
            path,
            name=download_filename(session, asset) or path.name,
            media_type=asset.mime_type or "application/octet-stream",
            kind="video",
            subfolder=story_folder(session, asset.project_id),
        )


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
