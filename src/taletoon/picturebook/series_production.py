"""Series-specific production gates shared by the workbench and production graph."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleVisualVersion,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.story_library.series_repositories import (
    ensure_chapter_run,
    ensure_series_picturebook_project,
    get_series,
    list_series_chapters,
    lock_chapter_visual_version,
    update_chapter_run,
)


@dataclass(frozen=True)
class RequiredCharacterForm:
    character_id: str
    form_key: str


@dataclass(frozen=True)
class ChapterContinueTarget:
    series_id: str
    chapter_key: str
    run_id: str
    project_id: str
    episode_no: int
    stage: str
    adaptation_id: str | None = None
    episode_id: str | None = None
    visual_version_id: str | None = None
    missing_forms: tuple[RequiredCharacterForm, ...] = ()
    delivery_available: bool = False
    delivery_manifest: dict[str, object] | None = None
    next_action: str = ""

    def to_event_payload(self) -> dict[str, object]:
        return {
            "series_id": self.series_id,
            "chapter_key": self.chapter_key,
            "chapter_run_id": self.run_id,
            "project_id": self.project_id,
            "adaptation_id": self.adaptation_id,
            "episode_id": self.episode_id,
            "episode_no": self.episode_no,
            "visual_version_id": self.visual_version_id,
            "stage": self.stage,
            "next_action": self.next_action,
            "delivery_available": self.delivery_available,
            "delivery_manifest": self.delivery_manifest or {},
            "missing_forms": [
                {
                    "character_id": item.character_id,
                    "form_key": item.form_key,
                }
                for item in self.missing_forms
            ],
            "retry_target": {
                "series_id": self.series_id,
                "chapter_key": self.chapter_key,
                "chapter_run_id": self.run_id,
            },
        }


class SeriesChapterActionRequiredError(RuntimeError):
    """Raised when a series chapter cannot enter production without manual action."""

    def __init__(self, target: ChapterContinueTarget) -> None:
        missing_labels = (
            "、".join(f"{item.character_id}/{item.form_key}" for item in target.missing_forms) or target.stage
        )
        super().__init__(f"章节 {target.chapter_key} 需要人工处理后才能继续：{missing_labels}")
        self.target = target
        self.retryable = False


def missing_chapter_character_forms(
    session: Session,
    *,
    visual_version_id: str,
    chapter_key: str,
) -> list[RequiredCharacterForm]:
    """Return each required identity/form without an approved usable reference sheet."""
    chapter = next(
        (item for item in list_series_chapters(session, series_key="odyssey") if item.chapter_key == chapter_key),
        None,
    )
    if chapter is None:
        raise ValueError(f"unknown series chapter {chapter_key}")
    approved = {
        (sheet.character_id, sheet.form_key)
        for sheet in session.scalars(
            select(FairyTaleCharacterDesignSheet).where(
                FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id,
                FairyTaleCharacterDesignSheet.status == "approved",
            )
        )
        if sheet.asset_ids_json
    }
    return [
        RequiredCharacterForm(character_id=str(item["character_id"]), form_key=str(item.get("form_key") or "default"))
        for item in chapter.required_character_forms_json
        if (str(item["character_id"]), str(item.get("form_key") or "default")) not in approved
    ]


def require_chapter_character_forms(session: Session, *, visual_version_id: str, chapter_key: str) -> None:
    missing = missing_chapter_character_forms(
        session,
        visual_version_id=visual_version_id,
        chapter_key=chapter_key,
    )
    if missing:
        labels = "、".join(f"{item.character_id}/{item.form_key}" for item in missing)
        raise ValueError(f"章节 {chapter_key} 缺少已审核角色设定：{labels}")


def validate_chapter_visual_version(
    session: Session,
    *,
    series_id: str,
    chapter_key: str,
    visual_version_id: str,
) -> None:
    """Validate a migration target without creating or changing a chapter run."""
    series = get_series(session, series_id=series_id)
    if series is None or not series.project_id:
        raise ValueError(f"unknown story series {series_id}")
    chapter = next(
        (item for item in list_series_chapters(session, series_id=series_id) if item.chapter_key == chapter_key),
        None,
    )
    if chapter is None:
        raise ValueError(f"unknown chapter {chapter_key} for series {series_id}")
    adaptation = session.scalar(
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == series.project_id)
        .where(StoryAdaptationRecord.source_id == chapter_key)
        .where(StoryAdaptationRecord.status == "confirmed")
    )
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(FairyTaleVisualVersion.visual_version_id == visual_version_id)
    )
    if (
        visual is None
        or visual.status != "approved"
        or visual.project_id != series.project_id
        or adaptation is None
        or visual.adaptation_id != adaptation.adaptation_id
    ):
        raise ValueError(f"visual version {visual_version_id} is not an approved target for chapter {chapter_key}")


def get_chapter_continue_target(
    session: Session,
    *,
    series_id: str,
    chapter_key: str,
) -> ChapterContinueTarget:
    series = get_series(session, series_id=series_id)
    if series is None:
        raise ValueError(f"unknown story series {series_id}")
    if not series.project_id:
        project = ensure_series_picturebook_project(session, series_id=series_id)
        run = ensure_chapter_run(
            session,
            series_id=series_id,
            chapter_key=chapter_key,
            project_id=project.project_id,
        )
        update_chapter_run(session, run_id=run.run_id, status="planning")
        return ChapterContinueTarget(
            series_id=series_id,
            chapter_key=chapter_key,
            run_id=run.run_id,
            project_id=project.project_id,
            episode_no=0,
            stage="project_setup",
            next_action="任务完成后刷新本章，继续审核故事规划和分集边界。",
        )

    run = ensure_chapter_run(
        session,
        series_id=series_id,
        chapter_key=chapter_key,
        project_id=series.project_id,
    )
    adaptation = session.scalar(
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == series.project_id)
        .where(StoryAdaptationRecord.source_id == chapter_key)
        .where(StoryAdaptationRecord.status == "confirmed")
        .order_by(
            StoryAdaptationRecord.is_current.desc(),
            StoryAdaptationRecord.confirmed_at.desc(),
            StoryAdaptationRecord.version.desc(),
            StoryAdaptationRecord.id.desc(),
        )
    )
    if adaptation is None:
        run = ensure_chapter_run(
            session,
            series_id=series_id,
            chapter_key=chapter_key,
            project_id=series.project_id,
        )
        update_chapter_run(session, run_id=run.run_id, status="planning")
        return ChapterContinueTarget(
            series_id=series_id,
            chapter_key=chapter_key,
            run_id=run.run_id,
            project_id=series.project_id,
            episode_no=0,
            stage="planning",
            next_action="先完成本章故事规划与分集审核，再进入角色和分镜门禁。",
        )

    if run.visual_version_id:
        visual = session.scalar(
            select(FairyTaleVisualVersion)
            .where(FairyTaleVisualVersion.visual_version_id == run.visual_version_id)
            .where(FairyTaleVisualVersion.project_id == series.project_id)
        )
        if visual is None:
            raise ValueError(f"chapter run {run.run_id} locked visual version {run.visual_version_id} does not exist")
    else:
        visual = session.scalar(
            select(FairyTaleVisualVersion)
            .where(FairyTaleVisualVersion.project_id == series.project_id)
            .where(FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id)
            .where(FairyTaleVisualVersion.status == "approved")
            .order_by(
                FairyTaleVisualVersion.approved_at.desc(),
                FairyTaleVisualVersion.version_no.desc(),
                FairyTaleVisualVersion.id.desc(),
            )
        )
        if visual is None:
            return ChapterContinueTarget(
                series_id=series_id,
                chapter_key=chapter_key,
                run_id=run.run_id,
                project_id=series.project_id,
                adaptation_id=adaptation.adaptation_id,
                episode_no=0,
                stage="visual_setup",
                next_action="先创建并生成角色设定板，再确认角色视觉设定。",
            )
        lock_chapter_visual_version(session, run_id=run.run_id, visual_version_id=visual.visual_version_id)

    episodes = list(
        session.scalars(
            select(StoryEpisodeRecord)
            .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
            .where(StoryEpisodeRecord.status == "confirmed")
            .order_by(StoryEpisodeRecord.episode_no.asc(), StoryEpisodeRecord.id.asc())
        )
    )
    if not episodes:
        raise ValueError(f"adaptation {adaptation.adaptation_id} has no confirmed episodes for chapter {chapter_key}")
    if run.episode_id:
        episode = next((item for item in episodes if item.episode_id == run.episode_id), None)
        if episode is None:
            raise ValueError(f"chapter run {run.run_id} is bound to missing episode {run.episode_id}")
    else:
        if len(episodes) != 1:
            raise ValueError(
                f"chapter {chapter_key} has {len(episodes)} confirmed episodes but no bound target episode"
            )
        episode = episodes[0]
        update_chapter_run(session, run_id=run.run_id, episode_id=episode.episode_id)

    missing = tuple(
        missing_chapter_character_forms(
            session,
            visual_version_id=visual.visual_version_id,
            chapter_key=chapter_key,
        )
    )
    from taletoon.picturebook.production_repositories import get_series_chapter_variant

    variant = get_series_chapter_variant(
        session,
        project_id=series.project_id,
        chapter_run_id=run.run_id,
    )
    manifest = dict(variant.output_manifest_json or {}) if variant is not None else {}
    delivery_available = bool(
        variant is not None and (variant.status in {"succeeded", "completed"} or manifest.get("episodes"))
    )
    stage = (
        "completed"
        if run.status == "completed"
        else (
            "character_preparation"
            if missing
            else "storyboard"
            if run.status == "waiting_storyboard_confirmation"
            else "production"
        )
    )
    return ChapterContinueTarget(
        series_id=series_id,
        chapter_key=chapter_key,
        run_id=run.run_id,
        project_id=series.project_id,
        adaptation_id=adaptation.adaptation_id,
        episode_id=episode.episode_id,
        episode_no=int(episode.episode_no),
        visual_version_id=visual.visual_version_id,
        stage=stage,
        missing_forms=missing,
        delivery_available=delivery_available,
        delivery_manifest=manifest,
        next_action=(
            "可查看已完成交付物。"
            if stage == "completed"
            else "补齐角色设定后继续。"
            if stage == "character_preparation"
            else "确认分镜后继续生产。"
            if stage == "storyboard"
            else "提交本章生产任务。"
        ),
    )
