from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    PicturebookDeliveryVariant,
    PicturebookProductionNode,
    PicturebookProject,
    StoryLibrarySeries,
    StoryLibrarySeriesChapter,
    StorySeriesChapterRun,
    WorkbenchTask,
)


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def create_series(session: Session, *, series_key: str, root_story_id: str) -> StoryLibrarySeries:
    existing = session.scalar(select(StoryLibrarySeries).where(StoryLibrarySeries.series_key == series_key))
    if existing is not None:
        if existing.root_story_id != root_story_id:
            raise ValueError(f"series {series_key} already belongs to another root story")
        return existing
    series = StoryLibrarySeries(series_id=_id("sls"), series_key=series_key, root_story_id=root_story_id)
    session.add(series)
    session.flush()
    return series


def create_series_chapter(
    session: Session,
    *,
    series_id: str,
    chapter_key: str,
    chapter_no: int,
    title_zh: str = "",
    title_en: str = "",
    source_range_json: dict | None = None,
    required_character_forms_json: list | None = None,
) -> StoryLibrarySeriesChapter:
    existing = session.scalar(
        select(StoryLibrarySeriesChapter).where(StoryLibrarySeriesChapter.chapter_key == chapter_key)
    )
    if existing is not None:
        if existing.series_id != series_id or existing.chapter_no != chapter_no:
            raise ValueError(f"chapter {chapter_key} is already assigned to another series position")
        return existing
    chapter = StoryLibrarySeriesChapter(
        series_id=series_id,
        chapter_key=chapter_key,
        chapter_no=chapter_no,
        title_zh=title_zh,
        title_en=title_en,
        source_range_json=source_range_json or {},
        required_character_forms_json=required_character_forms_json or [],
    )
    session.add(chapter)
    session.flush()
    return chapter


def list_series_chapters(
    session: Session,
    *,
    series_id: str | None = None,
    series_key: str | None = None,
) -> list[StoryLibrarySeriesChapter]:
    if (series_id is None) == (series_key is None):
        raise ValueError("provide exactly one of series_id or series_key")
    if series_key is not None:
        series_id = session.scalar(
            select(StoryLibrarySeries.series_id).where(StoryLibrarySeries.series_key == series_key)
        )
        if series_id is None:
            return []
    return list(
        session.scalars(
            select(StoryLibrarySeriesChapter)
            .where(StoryLibrarySeriesChapter.series_id == series_id)
            .order_by(StoryLibrarySeriesChapter.chapter_no.asc(), StoryLibrarySeriesChapter.id.asc())
        )
    )


def get_series(session: Session, *, series_id: str) -> StoryLibrarySeries | None:
    return session.scalar(select(StoryLibrarySeries).where(StoryLibrarySeries.series_id == series_id))


def resolve_series(session: Session, identifier: str) -> StoryLibrarySeries | None:
    """Resolve a public series identifier without changing downstream ownership checks."""
    series = get_series(session, series_id=identifier)
    if series is not None:
        return series
    return session.scalar(select(StoryLibrarySeries).where(StoryLibrarySeries.series_key == identifier))


def get_or_create_series_project(
    session: Session,
    *,
    series_id: str,
    project_id_factory,
) -> str:
    series = session.scalar(select(StoryLibrarySeries).where(StoryLibrarySeries.series_id == series_id))
    if series is None:
        raise ValueError(f"unknown story series {series_id}")
    if series.project_id:
        return series.project_id
    project_id = str(project_id_factory())
    if not project_id:
        raise ValueError("series project id must not be empty")
    series.project_id = project_id
    session.flush()
    return project_id


def ensure_series_picturebook_project(
    session: Session,
    *,
    series_id: str,
) -> PicturebookProject:
    """Bind one shared fairy-tale comic project to a series, creating it once."""
    series = session.scalar(select(StoryLibrarySeries).where(StoryLibrarySeries.series_id == series_id))
    if series is None:
        raise ValueError(f"unknown story series {series_id}")
    project_id = get_or_create_series_project(
        session,
        series_id=series_id,
        project_id_factory=lambda: _id("ft_series"),
    )
    project = session.scalar(select(PicturebookProject).where(PicturebookProject.project_id == project_id))
    if project is None:
        project = PicturebookProject(
            project_id=project_id,
            title=f"{series.series_key} 系列漫画短片",
            target_word="",
            age_range="13-17",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            source_type="story_library",
            source_ref_id=series.root_story_id,
            story_library_id=series.root_story_id,
            aspect_ratio="16:9",
            status="draft",
            story_brief={
                "series_id": series.series_id,
                "series_key": series.series_key,
                "root_story_id": series.root_story_id,
            },
        )
        session.add(project)
        session.flush()
    elif project.generation_mode != "fairy_tale_comic_v2":
        raise ValueError(f"series {series_id} is bound to a non-comic production project")
    return project


def ensure_chapter_run(
    session: Session,
    *,
    series_id: str,
    chapter_key: str,
    project_id: str,
) -> StorySeriesChapterRun:
    chapter = session.scalar(
        select(StoryLibrarySeriesChapter).where(
            StoryLibrarySeriesChapter.series_id == series_id,
            StoryLibrarySeriesChapter.chapter_key == chapter_key,
        )
    )
    if chapter is None:
        raise ValueError(f"unknown chapter {chapter_key} for series {series_id}")
    existing = get_chapter_run(session, series_id, chapter_key)
    if existing is not None:
        if existing.project_id != project_id:
            raise ValueError(f"chapter {chapter_key} is already bound to another project")
        return existing
    run = StorySeriesChapterRun(
        run_id=_id("scr"),
        series_id=series_id,
        chapter_key=chapter_key,
        project_id=project_id,
    )
    session.add(run)
    session.flush()
    return run


def get_chapter_run(session: Session, series_id: str, chapter_key: str) -> StorySeriesChapterRun | None:
    return session.scalar(
        select(StorySeriesChapterRun).where(
            StorySeriesChapterRun.series_id == series_id,
            StorySeriesChapterRun.chapter_key == chapter_key,
        )
    )


def _get_chapter_run_variant(session: Session, *, project_id: str, run_id: str) -> PicturebookDeliveryVariant | None:
    variants = session.scalars(
        select(PicturebookDeliveryVariant)
        .where(PicturebookDeliveryVariant.project_id == project_id)
        .where(PicturebookDeliveryVariant.language == "en")
        .order_by(PicturebookDeliveryVariant.id.desc())
    ).all()
    for variant in variants:
        policy = dict(variant.asset_reuse_policy_json or {})
        if str(policy.get("chapter_run_id") or "") == run_id:
            return variant
    return None


def _task_blocks_visual_version_rebind(task: WorkbenchTask) -> bool:
    status = str(task.status or "").strip().lower()
    if not status:
        return False
    if status.startswith("paused"):
        return True
    return status in {"queued", "pending", "running", "succeeded", "failed", "cancelled", "completed"}


def _node_blocks_visual_version_rebind(node: PicturebookProductionNode) -> bool:
    status = str(node.status or "").strip().lower()
    if list(node.artifact_ids_json or []):
        return True
    return status in {"running", "succeeded", "cancelled"}


def _chapter_visual_version_lock_conflict(session: Session, run: StorySeriesChapterRun) -> str | None:
    variant = _get_chapter_run_variant(session, project_id=run.project_id, run_id=run.run_id)
    if variant is not None:
        manifest = dict(variant.output_manifest_json or {})
        if str(variant.status or "").lower() in {"succeeded", "completed"} or manifest.get("episodes"):
            return "chapter run visual version is locked by produced delivery"

    tasks = session.scalars(
        select(WorkbenchTask)
        .where(WorkbenchTask.task_type.in_(("picturebook_production_job", "fairy_tale_automatic_production")))
        .order_by(WorkbenchTask.id.desc())
    ).all()
    for task in tasks:
        payload = dict(task.input_payload or {})
        payload_run_id = str(payload.get("chapter_run_id") or "")
        payload_variant_id = str(payload.get("delivery_variant_id") or payload.get("variant_id") or "")
        if payload_run_id == run.run_id or (variant is not None and payload_variant_id == variant.delivery_variant_id):
            if _task_blocks_visual_version_rebind(task):
                return "chapter run visual version is locked by production task"

    if variant is None:
        return None

    nodes = session.scalars(
        select(PicturebookProductionNode)
        .where(PicturebookProductionNode.delivery_variant_id == variant.delivery_variant_id)
        .order_by(PicturebookProductionNode.id.desc())
    ).all()
    for node in nodes:
        if _node_blocks_visual_version_rebind(node):
            return "chapter run visual version is locked by production node"
    return None


def lock_chapter_visual_version(session: Session, *, run_id: str, visual_version_id: str) -> StorySeriesChapterRun:
    run = session.scalar(select(StorySeriesChapterRun).where(StorySeriesChapterRun.run_id == run_id))
    if run is None:
        raise ValueError(f"unknown story series chapter run {run_id}")
    if run.visual_version_id and run.visual_version_id != visual_version_id:
        conflict = _chapter_visual_version_lock_conflict(session, run)
        if conflict is not None:
            raise ValueError(conflict)
    run.visual_version_id = visual_version_id
    session.flush()
    return run


_UNSET = object()


def update_chapter_run(
    session: Session,
    *,
    run_id: str,
    status: str | None = None,
    episode_id: str | object = _UNSET,
) -> StorySeriesChapterRun:
    run = session.scalar(select(StorySeriesChapterRun).where(StorySeriesChapterRun.run_id == run_id))
    if run is None:
        raise ValueError(f"unknown story series chapter run {run_id}")
    if status is not None:
        run.status = str(status)
    if episode_id is not _UNSET:
        run.episode_id = str(episode_id) if episode_id is not None else None
    session.flush()
    return run
