from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    StoryLibraryDocument,
    StoryLibraryItem,
    StoryLibraryProjectLink,
    StoryLibraryReview,
    StoryLibraryVersion,
)
from taletoon.story_library.canonical_editions import get_canonical_edition
from taletoon.story_library.documents import StoryDocumentError, store_story_document
from taletoon.story_library.schemas import (
    ContentInputMode,
    StoryLibraryCreateRequest,
    StoryLibraryStatus,
    StoryLibraryUpdateRequest,
)


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def get_story(session: Session, story_id: str) -> StoryLibraryItem | None:
    return session.scalar(select(StoryLibraryItem).where(StoryLibraryItem.story_id == story_id))


def get_version(session: Session, version_id: str) -> StoryLibraryVersion | None:
    return session.scalar(select(StoryLibraryVersion).where(StoryLibraryVersion.version_id == version_id))


def get_document(session: Session, document_id: str) -> StoryLibraryDocument | None:
    return session.scalar(select(StoryLibraryDocument).where(StoryLibraryDocument.document_id == document_id))


def latest_review(session: Session, version_id: str) -> StoryLibraryReview | None:
    return session.scalar(
        select(StoryLibraryReview)
        .where(StoryLibraryReview.version_id == version_id)
        .order_by(desc(StoryLibraryReview.created_at), desc(StoryLibraryReview.id))
        .limit(1)
    )


def create_story_draft(session: Session, request: StoryLibraryCreateRequest) -> StoryLibraryItem:
    story_id, version_id = _id("sl"), _id("slv")
    mode = ContentInputMode.PASTED_TEXT.value if request.full_text else ContentInputMode.SUMMARY_ONLY.value
    item = StoryLibraryItem(
        story_id=story_id,
        story_type=request.story_type.value,
        title_zh=request.title_zh,
        title_en=request.title_en,
        author_or_source=request.author_or_source,
        source_url=request.source_url,
        status=StoryLibraryStatus.DRAFT.value,
        current_version_id=version_id,
    )
    edition = get_canonical_edition(request.source_edition_id) if request.source_edition_id else {}
    version = StoryLibraryVersion(
        version_id=version_id,
        story_id=story_id,
        version_no=1,
        summary=request.summary,
        full_text=request.full_text,
        aliases_json=request.aliases,
        content_input_mode=mode,
        source_snapshot_json={
            "story_type": request.story_type.value,
            "author_or_source": request.author_or_source,
            "source_url": request.source_url,
        },
        source_mode=request.source_mode.value,
        source_edition_snapshot_json=edition,
        author_fact_card_json=request.author_fact_card,
    )
    session.add_all([item, version])
    session.flush()
    return item


def create_revision(session: Session, story_id: str, request: StoryLibraryUpdateRequest) -> StoryLibraryVersion:
    item = get_story(session, story_id)
    if item is None or not item.current_version_id:
        raise ValueError("故事不存在")
    current = get_version(session, item.current_version_id)
    if current is None:
        raise ValueError("故事当前版本不存在")
    version_id = _id("slv")
    mode = (
        ContentInputMode.PASTED_TEXT.value
        if request.full_text
        else (ContentInputMode.UPLOADED_DOCUMENT.value if request.document_id else ContentInputMode.SUMMARY_ONLY.value)
    )
    snapshot = dict(current.source_snapshot_json or {})
    snapshot.update(
        {
            "author_or_source": request.author_or_source or item.author_or_source,
            "source_url": request.source_url or item.source_url,
            "story_type": item.story_type,
        }
    )
    version = StoryLibraryVersion(
        version_id=version_id,
        story_id=story_id,
        version_no=current.version_no + 1,
        summary=request.summary,
        full_text=request.full_text,
        aliases_json=request.aliases,
        content_input_mode=mode,
        source_snapshot_json=snapshot,
        source_mode=current.source_mode,
        source_edition_snapshot_json=dict(current.source_edition_snapshot_json or {}),
        author_fact_card_json=dict(current.author_fact_card_json or {}),
        edit_reason=request.edit_reason,
    )
    item.current_version_id = version_id
    item.status = StoryLibraryStatus.DRAFT.value
    item.is_active = bool(item.approved_version_id)
    item.author_or_source = snapshot["author_or_source"]
    item.source_url = snapshot["source_url"]
    item.title_en = request.title_en or item.title_en
    session.add(version)
    session.flush()
    if request.document_id:
        document = get_document(session, request.document_id)
        if document is None or document.version_id != current.version_id:
            raise ValueError("上传文档必须属于当前故事版本")
        try:
            data = Path(document.storage_path).read_bytes()
            path, extracted = store_story_document(story_id, version_id, document.original_filename, data)
        except (OSError, StoryDocumentError) as exc:
            raise ValueError(f"无法复用上传文档：{exc}") from exc
        add_document(
            session,
            version_id=version_id,
            storage_path=path,
            filename=document.original_filename,
            byte_size=len(data),
            extracted_text=extracted,
            mime_type=document.mime_type,
        )
    return version


def add_document(
    session: Session,
    *,
    version_id: str,
    storage_path: str,
    filename: str,
    byte_size: int,
    extracted_text: str,
    mime_type: str,
) -> StoryLibraryDocument:
    record = StoryLibraryDocument(
        document_id=_id("sld"),
        version_id=version_id,
        storage_path=storage_path,
        original_filename=filename,
        mime_type=mime_type,
        byte_size=byte_size,
        extracted_text=extracted_text,
    )
    session.add(record)
    session.flush()
    return record


def documents_for_version(session: Session, version_id: str) -> list[StoryLibraryDocument]:
    return list(
        session.scalars(select(StoryLibraryDocument).where(StoryLibraryDocument.version_id == version_id)).all()
    )


def list_versions(session: Session, story_id: str) -> list[StoryLibraryVersion]:
    return list(
        session.scalars(
            select(StoryLibraryVersion)
            .where(StoryLibraryVersion.story_id == story_id)
            .order_by(StoryLibraryVersion.version_no.desc())
        ).all()
    )


def serialize_version(session: Session, version: StoryLibraryVersion) -> dict[str, Any]:
    review = latest_review(session, version.version_id)
    return {
        "version_id": version.version_id,
        "version_no": version.version_no,
        "summary": version.summary,
        "content_input_mode": version.content_input_mode,
        "edit_reason": version.edit_reason,
        "source_snapshot_path": version.source_snapshot_path,
        "source_snapshot_hash": version.source_snapshot_hash,
        "source_language": version.source_language,
        "edition_metadata": dict(version.edition_metadata_json or {}),
        "created_at": version.created_at.isoformat() if version.created_at else None,
        "review_status": review.status if review else None,
        "risk_level": review.risk_level if review else None,
        "rejection_reason": review.rejection_reason if review else "",
    }


def list_items(
    session: Session,
    *,
    story_type: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    origin_kind: str | None = None,
    collection_key: str | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[StoryLibraryItem], int]:
    query = select(StoryLibraryItem)
    if story_type:
        query = query.where(StoryLibraryItem.story_type == story_type)
    if status:
        query = query.where(StoryLibraryItem.status == status)
    if origin_kind:
        query = query.where(StoryLibraryItem.origin_kind == origin_kind)
    if collection_key:
        query = query.where(StoryLibraryItem.collection_key == collection_key)
    if q.strip():
        query = query.where(StoryLibraryItem.title_zh.contains(q.strip()))
    if risk_level:
        versions = select(StoryLibraryReview.version_id).where(StoryLibraryReview.risk_level == risk_level)
        query = query.where(StoryLibraryItem.current_version_id.in_(versions))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        session.scalars(
            query.order_by(desc(StoryLibraryItem.updated_at)).offset((page - 1) * page_size).limit(page_size)
        ).all()
    )
    return rows, total


def create_review(
    session: Session, version_id: str, payload: dict[str, Any], *, diagnostics: dict[str, Any] | None = None
) -> StoryLibraryReview:
    review = StoryLibraryReview(
        review_id=_id("slr"),
        version_id=version_id,
        status="completed",
        risk_level=payload["risk_level"],
        risk_findings_json=payload.get("risk_findings", []),
        source_check_json=payload.get("source_check", {}),
        completeness_check_json=payload.get("completeness_check", {}),
        blocking_issues_json=payload.get("blocking_issues", []),
        character_bible_json=payload.get("characters", []),
        source_beats_json=payload.get("required_beats", []),
        story_map_json=payload.get("story_map", []),
        episode_suggestions_json=payload.get("episode_suggestions", []),
        text_storyboard_json=payload.get("text_storyboard", []),
        diagnostics_json=diagnostics or payload.get("diagnostics", {}),
        fact_contract_json=payload.get("fact_contract", {}),
        fidelity_result_json=payload.get("fidelity_result", {}),
        narrative_beats_json=payload.get("narrative_beats", []),
        story_quality_result_json=payload.get("story_quality_result", {}),
    )
    session.add(review)
    session.flush()
    return review


def project_count(session: Session, story_id: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(StoryLibraryProjectLink)
            .where(StoryLibraryProjectLink.story_id == story_id)
        )
        or 0
    )


def serialize_story(session: Session, item: StoryLibraryItem) -> dict[str, Any]:
    version = get_version(session, item.current_version_id) if item.current_version_id else None
    review = latest_review(session, item.current_version_id) if item.current_version_id else None
    fidelity = dict(getattr(review, "fidelity_result_json", {}) or {}) if review else {}
    eligible = (
        bool(fidelity.get("production_eligible"))
        and item.status == StoryLibraryStatus.APPROVED.value
        and item.is_active
    )
    reason = (
        "可进入生产"
        if eligible
        else (
            "等待事实契约审核" if item.system_managed and not item.approved_version_id else "来源或审核未满足生产条件"
        )
    )
    return {
        "story_id": item.story_id,
        "story_type": item.story_type,
        "origin_kind": item.origin_kind,
        "collection_key": item.collection_key,
        "system_managed": item.system_managed,
        "seed_manifest_version": item.seed_manifest_version,
        "title_zh": item.title_zh,
        "title_en": item.title_en,
        "author_or_source": item.author_or_source,
        "source_url": item.source_url,
        "status": item.status,
        "is_active": item.is_active,
        "current_version_id": item.current_version_id,
        "approved_version_id": item.approved_version_id,
        "version_no": version.version_no if version else 0,
        "summary": version.summary if version else "",
        "aliases": list(version.aliases_json or []) if version else [],
        "source_mode": getattr(version, "source_mode", "legacy_summary_only") if version else "legacy_summary_only",
        "source_snapshot_path": getattr(version, "source_snapshot_path", "") if version else "",
        "source_snapshot_hash": getattr(version, "source_snapshot_hash", "") if version else "",
        "production_eligible": eligible,
        "production_status_reason": reason,
        "risk_level": review.risk_level if review else None,
        "blocking_issues": list(review.blocking_issues_json or []) if review else [],
        "project_count": project_count(session, item.story_id),
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def mark_approved(session: Session, item: StoryLibraryItem, review: StoryLibraryReview) -> None:
    item.status, item.approved_version_id, item.is_active = StoryLibraryStatus.APPROVED.value, review.version_id, True
    review.manual_override_risk = review.risk_level == "high"
    review.confirmed_by, review.confirmed_at = "local_user", datetime.now(UTC)
    session.flush()
