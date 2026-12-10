from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse

from taletoon.config import Settings
from taletoon.db.session import session_scope
from taletoon.story_library.documents import StoryDocumentError, store_story_document
from taletoon.story_library.repositories import (
    add_document,
    create_revision,
    create_story_draft,
    get_story,
    get_version,
    latest_review,
    list_items,
    list_versions,
    serialize_story,
    serialize_version,
)
from taletoon.story_library.schemas import (
    DeletionRequest,
    RejectionRequest,
    StoryLibraryCreateRequest,
    StoryLibraryUpdateRequest,
)
from taletoon.story_library.series_repositories import list_series_chapters, resolve_series
from taletoon.story_library.service import (
    StoryLibraryStateError,
    approve_story,
    archive_story,
    delete_story_files,
    reject_story,
    restore_story,
)

router = APIRouter(prefix="/story-library", tags=["story-library"])


def _error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=409 if isinstance(exc, StoryLibraryStateError) else 422, detail=str(exc))


def _chat(messages, **kwargs):
    from taletoon.llm.client import chat_json

    return chat_json(messages, max_tokens=6000, temperature=0.2, **kwargs)


@router.get("/view", response_class=HTMLResponse)
def view() -> HTMLResponse:
    from taletoon.api.pages.story_library_page import render_story_library_page

    return HTMLResponse(render_story_library_page({}))


@router.get("/items")
def items(
    story_type: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    origin_kind: str | None = None,
    q: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    with session_scope(Settings().database_url) as session:
        rows, total = list_items(
            session,
            story_type=story_type,
            status=status,
            risk_level=risk_level,
            origin_kind=origin_kind,
            q=q,
            page=page,
            page_size=page_size,
        )
        return {
            "items": [serialize_story(session, row) for row in rows],
            "pagination": {"page": page, "page_size": page_size, "total": total},
        }


@router.get("/catalog")
def catalog(
    collection: str | None = None, q: str = "", page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)
) -> dict:
    """Read-only catalog view for imported public-domain stories."""
    with session_scope(Settings().database_url) as session:
        rows, total = list_items(
            session, origin_kind="seeded_public_domain", collection_key=collection, q=q, page=page, page_size=page_size
        )
        return {
            "items": [serialize_story(session, row) for row in rows],
            "pagination": {"page": page, "page_size": page_size, "total": total},
            "collections": sorted({row.collection_key for row in rows}),
        }


@router.post("/items")
def create(request: StoryLibraryCreateRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        return serialize_story(session, create_story_draft(session, request))


@router.get("/items/{story_id}")
def detail(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        item = get_story(session, story_id)
        if item is None:
            raise HTTPException(status_code=404, detail="故事不存在")
        version = get_version(session, item.current_version_id) if item.current_version_id else None
        review = latest_review(session, item.current_version_id) if item.current_version_id else None
        series = resolve_series(session, story_id)
        series_payload = None
        if series is not None and series.root_story_id == story_id:
            source = dict(version.source_snapshot_json or {}) if version else {}
            series_payload = {
                "series_id": series.series_id,
                "series_key": series.series_key,
                "root_story_id": series.root_story_id,
                "summary": version.summary if version else "",
                "source_attribution": source.get("source_attribution") or item.author_or_source,
                "source_url": source.get("source_url") or item.source_url,
                "chapters": [
                    {
                        "chapter_key": chapter.chapter_key,
                        "chapter_no": chapter.chapter_no,
                        "title_zh": chapter.title_zh,
                        "title_en": chapter.title_en,
                        "summary": (chapter.source_range_json or {}).get("summary", ""),
                        "source_range": dict(chapter.source_range_json or {}),
                    }
                    for chapter in list_series_chapters(session, series_id=series.series_id)
                ],
                "workbench_url": f"/picturebooks/fairy-tale-comic/view?series={series.series_key}",
            }
        return {
            "item": serialize_story(session, item),
            "version": {
                "version_id": version.version_id,
                "version_no": version.version_no,
                "summary": version.summary,
                "full_text": version.full_text,
                "aliases": version.aliases_json,
                "content_input_mode": version.content_input_mode,
                "source_mode": version.source_mode,
                "source_edition": version.source_edition_snapshot_json,
                "author_fact_card": version.author_fact_card_json,
            }
            if version
            else None,
            "review": {
                "risk_level": review.risk_level,
                "risk_findings": review.risk_findings_json,
                "source_check": review.source_check_json,
                "completeness_check": review.completeness_check_json,
                "blocking_issues": review.blocking_issues_json,
                "characters": review.character_bible_json,
                "required_beats": review.source_beats_json,
                "story_map": review.story_map_json,
                "episode_suggestions": review.episode_suggestions_json,
                "text_storyboard": review.text_storyboard_json,
                "fact_contract": review.fact_contract_json,
                "fidelity_result": review.fidelity_result_json,
                "narrative_beats": review.narrative_beats_json,
                "story_quality_result": review.story_quality_result_json,
                "diagnostics": review.diagnostics_json,
            }
            if review
            else None,
            "series": series_payload,
        }


@router.get("/items/{story_id}/versions")
def versions(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        if get_story(session, story_id) is None:
            raise HTTPException(status_code=404, detail="故事不存在")
        return {
            "story_id": story_id,
            "versions": [serialize_version(session, row) for row in list_versions(session, story_id)],
        }


@router.patch("/items/{story_id}")
def update(story_id: str, request: StoryLibraryUpdateRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            create_revision(session, story_id, request)
            return serialize_story(session, get_story(session, story_id))
        except (ValueError, StoryLibraryStateError) as exc:
            raise _error(exc) from exc


@router.post("/items/{story_id}/documents")
async def upload(story_id: str, file: UploadFile = File(...)) -> dict:
    data = await file.read()
    with session_scope(Settings().database_url) as session:
        item = get_story(session, story_id)
        if item is None or not item.current_version_id:
            raise HTTPException(status_code=404, detail="故事不存在")
        version = get_version(session, item.current_version_id)
        if version is not None and version.full_text.strip():
            raise HTTPException(status_code=422, detail="粘贴原文和上传文档必须二选一")
        try:
            path, extracted = store_story_document(
                story_id, item.current_version_id, file.filename or "story.txt", data
            )
            doc = add_document(
                session,
                version_id=item.current_version_id,
                storage_path=path,
                filename=file.filename or "story.txt",
                byte_size=len(data),
                extracted_text=extracted,
                mime_type=file.content_type or "application/octet-stream",
            )
            return {
                "document_id": doc.document_id,
                "filename": doc.original_filename,
                "extracted_chars": len(extracted),
            }
        except StoryDocumentError as exc:
            raise _error(exc) from exc


@router.post("/items/{story_id}/review")
def review(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        item = get_story(session, story_id)
        if item is None:
            raise HTTPException(status_code=404, detail="故事不存在")
        if item.status == "archived":
            raise HTTPException(status_code=409, detail="已下架故事不能校验")
    from taletoon.workbench.runner import runner

    return runner.submit_story_library_review(story_id=story_id)


@router.post("/items/{story_id}/approve")
def approve(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            approve_story(session, story_id)
            return serialize_story(session, get_story(session, story_id))
        except StoryLibraryStateError as exc:
            raise _error(exc) from exc


@router.post("/items/{story_id}/reject")
def reject(story_id: str, request: RejectionRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            reject_story(session, story_id, request.reason)
            return serialize_story(session, get_story(session, story_id))
        except StoryLibraryStateError as exc:
            raise _error(exc) from exc


@router.post("/items/{story_id}/archive")
def archive(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            archive_story(session, story_id)
            return serialize_story(session, get_story(session, story_id))
        except StoryLibraryStateError as exc:
            raise _error(exc) from exc


@router.post("/items/{story_id}/restore")
def restore(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            restore_story(session, story_id)
            return serialize_story(session, get_story(session, story_id))
        except StoryLibraryStateError as exc:
            raise _error(exc) from exc


@router.get("/items/{story_id}/deletion-preview")
def deletion_preview(story_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        item = get_story(session, story_id)
        if item is None:
            raise HTTPException(status_code=404, detail="故事不存在")
        from taletoon.db.models import PicturebookProject, StoryLibraryProjectLink, StoryLibraryVersion

        links = session.query(StoryLibraryProjectLink).filter_by(story_id=story_id).all()
        projects = []
        for link in links:
            project = session.query(PicturebookProject).filter_by(project_id=link.project_id).one_or_none()
            projects.append({"project_id": link.project_id, "title": project.title if project else "已删除项目"})
        return {
            "story_id": story_id,
            "title_zh": item.title_zh,
            "versions": session.query(StoryLibraryVersion).filter_by(story_id=story_id).count(),
            "projects": projects,
            "irreversible": True,
        }


@router.delete("/items/{story_id}")
def delete(story_id: str, request: DeletionRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        item = get_story(session, story_id)
        if item is None:
            raise HTTPException(status_code=404, detail="故事不存在")
        if request.confirm_title != item.title_zh:
            raise HTTPException(status_code=409, detail="请输入精确故事名称后再删除")
        from taletoon.db.models import StoryLibraryProjectLink
        from taletoon.workbench.runner import TaskCancellationError, runner

        project_ids = [
            row.project_id for row in session.query(StoryLibraryProjectLink).filter_by(story_id=story_id).all()
        ]
        try:
            runner.cancel_tasks_for_project_ids(project_ids)
            delete_story_files(session, story_id)
        except TaskCancellationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"deleted": True, "story_id": story_id}
