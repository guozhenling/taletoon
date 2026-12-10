"""童话漫画 v2 仓储层：来源、改编版本、剧集、分镜的创建、版本读取、确认与序列化。

非破坏性：新版本不删除旧版本，只把旧版本 ``is_current`` 置为 False。历史资产不回填。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
import uuid

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleSourceRecord,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.fairy_tale_models import (
    AdaptationCharacter,
    CharacterLifecycleEntry,
    DialogueSegment,
    FairyTaleEndingType,
    FairyTaleSource,
    IndependentReviewResult,
    NarrativeBeat,
    NarrativeBridge,
    SourceCharacter,
    SourceStoryBeat,
    StoryAdaptationDraft,
    StoryboardFrameDraft,
    StoryboardImagePrompt,
    StoryEpisodeDraft,
    StoryFactLedgerEntry,
    StoryMapNode,
    StorySceneBeat,
    StorySourceReviewStatus,
    TtsStyle,
)


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# --------------------------------------------------------------------------- source


def upsert_fairy_tale_source(session: Session, source: FairyTaleSource) -> FairyTaleSourceRecord:
    record = session.execute(
        select(FairyTaleSourceRecord).where(FairyTaleSourceRecord.source_id == source.source_id)
    ).scalar_one_or_none()
    payload = _source_record_payload(source)
    if record is None:
        record = FairyTaleSourceRecord(source_id=source.source_id, **payload)
        session.add(record)
    else:
        for key, value in payload.items():
            setattr(record, key, value)
    session.flush()
    return record


def _source_record_payload(source: FairyTaleSource) -> dict[str, Any]:
    return {
        "story_key": source.story_key,
        "title_zh": source.title_zh,
        "title_en": source.title_en,
        "source_family": source.source_family,
        "source_language": source.source_language,
        "source_edition": source.source_edition,
        "source_version": source.source_version,
        "aliases_json": list(source.aliases),
        "default_edition_label": source.default_edition_label,
        "source_url": source.source_url,
        "source_attribution": source.source_attribution,
        "public_domain_review_status": source.public_domain_review_status.value,
        "reviewed_at": source.reviewed_at,
        "review_notes": source.review_notes,
        "adaptation_policy": source.adaptation_policy,
        "forbidden_reference_notes": list(source.forbidden_reference_notes),
        "active": source.active,
        "source_beats_json": [beat.model_dump() for beat in source.source_beats],
        "characters_json": [char.model_dump() for char in source.characters],
        "story_contract_json": dict(source.story_contract),
        "visual_policy_json": dict(source.visual_policy),
    }


def serialize_source(record: FairyTaleSourceRecord) -> FairyTaleSource:
    return FairyTaleSource(
        source_id=record.source_id,
        story_key=record.story_key,
        title_zh=record.title_zh,
        title_en=record.title_en,
        source_family=record.source_family,
        source_language=record.source_language,
        source_edition=record.source_edition,
        source_version=getattr(record, "source_version", "v1") or "v1",
        aliases=list(getattr(record, "aliases_json", []) or []),
        default_edition_label=getattr(record, "default_edition_label", "") or "",
        source_url=record.source_url,
        source_attribution=record.source_attribution,
        public_domain_review_status=StorySourceReviewStatus(record.public_domain_review_status),
        reviewed_at=record.reviewed_at,
        review_notes=record.review_notes,
        adaptation_policy=record.adaptation_policy,
        forbidden_reference_notes=list(record.forbidden_reference_notes or []),
        active=bool(record.active),
        source_beats=[SourceStoryBeat(**beat) for beat in (record.source_beats_json or [])],
        characters=[SourceCharacter(**char) for char in (record.characters_json or [])],
        story_contract=dict(getattr(record, "story_contract_json", {}) or {}),
        visual_policy=dict(getattr(record, "visual_policy_json", {}) or {}),
    )


# ----------------------------------------------------------------------- adaptation


def create_story_adaptation(
    session: Session,
    *,
    project_id: str,
    draft: StoryAdaptationDraft,
    plan_hash: str | None,
    confirmed: bool = False,
) -> StoryAdaptationRecord:
    """Persist a new adaptation version. Older versions are marked non-current but kept."""
    # mark prior current versions stale (non-destructive: rows preserved)
    for old in session.scalars(
        select(StoryAdaptationRecord).where(
            StoryAdaptationRecord.project_id == project_id,
            StoryAdaptationRecord.is_current.is_(True),
        )
    ).all():
        old.is_current = False
        if old.plan_status != "frozen":
            old.plan_status = "superseded"

    version = draft_version_for_project(session, project_id) + 1
    record = StoryAdaptationRecord(
        adaptation_id=_id("fa"),
        project_id=project_id,
        source_id=draft.source_id,
        source_version_id=draft.source_version_id,
        version=version,
        status="confirmed" if confirmed else "draft",
        age_range=draft.age_range,
        narration_language=draft.narration_language,
        pacing_preference=draft.pacing_preference,
        episode_strategy=draft.episode_strategy,
        story_quality_contract_version=draft.story_quality_contract_version,
        story_fact_ledger_json=[item.model_dump() for item in draft.story_fact_ledger],
        narrative_bridges_json=[item.model_dump() for item in draft.narrative_bridges],
        scene_beats_json=[item.model_dump() for item in draft.scene_beats],
        character_lifecycle_ledger_json=[item.model_dump() for item in draft.character_lifecycle_ledger],
        independent_review_json=draft.independent_review.model_dump(),
        full_synopsis=draft.full_synopsis,
        character_bible_json=[c.model_dump() for c in draft.character_bible],
        story_map_json=[n.model_dump() for n in draft.story_map],
        narrative_beats_json=[n.model_dump() for n in draft.narrative_beats],
        fidelity_result_json=dict(draft.fidelity_result),
        fact_contract_hash=str(draft.story_contract_snapshot.get("contract_hash", "")),
        source_beat_coverage_json=dict(draft.source_beat_coverage),
        quality_result_json=dict(draft.quality_result),
        prompt_version=draft.prompt_version,
        model_config_snapshot_json=dict(draft.model_config_snapshot),
        story_contract_snapshot_json=dict(draft.story_contract_snapshot),
        visual_bible_json=dict(draft.visual_bible),
        generation_diagnostics_json=dict(draft.generation_diagnostics),
        planning_prompt_versions_json=dict(draft.planning_prompt_versions),
        review_result_json=dict(draft.review_result),
        plan_hash=plan_hash,
        confirmed_at=datetime.now(UTC) if confirmed else None,
        is_current=True,
    )
    session.add(record)
    session.flush()

    for episode in draft.episodes:
        ep_record = _persist_episode(session, adaptation_id=record.adaptation_id, episode=episode)
        for frame in episode.frames:
            _persist_frame(session, episode_id=ep_record.episode_id, frame=frame)
    return record


def _persist_episode(session: Session, *, adaptation_id: str, episode: StoryEpisodeDraft) -> StoryEpisodeRecord:
    record = StoryEpisodeRecord(
        episode_id=_id("ep"),
        adaptation_id=adaptation_id,
        episode_no=episode.episode_no,
        title=episode.title,
        start_story_beat_id=episode.start_story_beat_id,
        end_story_beat_id=episode.end_story_beat_id,
        summary=episode.summary,
        opening_state_json=dict(episode.opening_state),
        closing_state_json=dict(episode.closing_state),
        narrative_beat_ids_json=[frame.narrative_beat_id for frame in episode.frames if frame.narrative_beat_id],
        ending_type=episode.ending_type.value,
        is_final_episode=episode.is_final_episode,
        estimated_duration_seconds=episode.estimated_duration_seconds,
        estimated_image_count=episode.estimated_image_count,
        estimated_cost_json=dict(episode.estimated_cost_json),
        episode_hash=_episode_hash(episode),
        status="draft",
    )
    session.add(record)
    session.flush()
    return record


def _persist_frame(session: Session, *, episode_id: str, frame: StoryboardFrameDraft) -> StoryboardFrameRecord:
    quality_checks = dict(frame.quality_checks)
    quality_checks["character_contract"] = {
        "required_character_ids": list(frame.required_character_ids),
        "forbidden_character_ids": list(frame.forbidden_character_ids),
        "named_actor_ids": list(frame.named_actor_ids),
        "background_extras": frame.background_extras,
        "scene_role": frame.scene_role,
    }
    record = StoryboardFrameRecord(
        frame_id=_id("fr"),
        episode_id=episode_id,
        frame_no=frame.frame_no,
        story_beat_id=frame.story_beat_id,
        narrative_beat_id=frame.narrative_beat_id,
        dramatic_function=frame.dramatic_function,
        source_beat_ids_json=list(frame.source_beat_ids),
        source_fact_ids_json=list(frame.source_fact_ids),
        narrative_bridge_ids_json=list(frame.narrative_bridge_ids),
        shot_purpose=frame.shot_purpose,
        visible_characters_json=list(frame.visible_characters),
        forbidden_characters_json=list(frame.forbidden_characters),
        continuity_anchors_json=dict(frame.continuity_anchors),
        causal_link_json=dict(frame.causal_link),
        emotional_transition_json=dict(frame.emotional_transition),
        character_state_json=dict(frame.character_state),
        characters_on_screen_json=list(frame.characters_on_screen),
        location=frame.location,
        props_json=list(frame.props),
        visual_action=frame.visual_action,
        emotional_state=frame.emotional_state,
        narration=frame.narration,
        dialogue_segments_json=[d.model_dump() for d in frame.dialogue_segments],
        subtitle_text=frame.subtitle_text,
        camera_direction=frame.camera_direction,
        image_prompt_json=frame.image_prompt.model_dump() if frame.image_prompt else {},
        tts_style_json=frame.tts_style.model_dump() if frame.tts_style else {},
        previous_state_json=dict(frame.previous_state),
        next_state_json=dict(frame.next_state),
        quality_checks_json=quality_checks,
        narration_word_count=frame.narration_word_count,
        dialogue_word_count=frame.dialogue_word_count,
        visual_constraints_json=dict(frame.visual_constraints),
        quality_result_json=dict(frame.quality_result),
        status="draft",
    )
    session.add(record)
    session.flush()
    return record


def _episode_hash(episode: StoryEpisodeDraft) -> str:
    from taletoon.picturebook.plan_identity import build_plan_hash

    payload = {
        "episode_no": episode.episode_no,
        "start": episode.start_story_beat_id,
        "end": episode.end_story_beat_id,
        "frames": [f.model_dump() for f in episode.frames],
    }
    return build_plan_hash(payload)


def draft_version_for_project(session: Session, project_id: str) -> int:
    rows = session.scalars(select(StoryAdaptationRecord).where(StoryAdaptationRecord.project_id == project_id)).all()
    return max((r.version for r in rows), default=0)


def get_latest_adaptation(session: Session, project_id: str) -> StoryAdaptationRecord | None:
    return session.scalars(
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == project_id, StoryAdaptationRecord.is_current.is_(True))
        .order_by(desc(StoryAdaptationRecord.version))
        .limit(1)
    ).one_or_none()


def get_adaptation_by_id(session: Session, adaptation_id: str) -> StoryAdaptationRecord | None:
    return session.scalars(
        select(StoryAdaptationRecord).where(StoryAdaptationRecord.adaptation_id == adaptation_id).limit(1)
    ).one_or_none()


def list_episodes(session: Session, adaptation_id: str) -> list[StoryEpisodeRecord]:
    return list(
        session.scalars(
            select(StoryEpisodeRecord)
            .where(StoryEpisodeRecord.adaptation_id == adaptation_id)
            .order_by(StoryEpisodeRecord.episode_no)
        ).all()
    )


def list_frames(session: Session, episode_id: str) -> list[StoryboardFrameRecord]:
    return list(
        session.scalars(
            select(StoryboardFrameRecord)
            .where(StoryboardFrameRecord.episode_id == episode_id)
            .order_by(StoryboardFrameRecord.frame_no)
        ).all()
    )


def is_plan_stale(session: Session, project_id: str, plan_hash: str) -> bool:
    """True when ``plan_hash`` does not match the latest/current adaptation's hash."""
    latest = get_latest_adaptation(session, project_id)
    if latest is None:
        return True
    return latest.plan_hash != plan_hash


def confirm_adaptation(
    session: Session,
    adaptation_id: str,
    *,
    quality_result: dict[str, Any] | None = None,
) -> StoryAdaptationRecord | None:
    record = get_adaptation_by_id(session, adaptation_id)
    if record is None:
        return None
    record.status = "confirmed"
    record.plan_status = "frozen"
    record.confirmed_at = datetime.now(UTC)
    if quality_result is not None:
        record.quality_result_json = dict(quality_result)
    # An approved adaptation freezes its episode boundaries as well. Older
    # persisted plans may still carry draft episode rows, so normalize those
    # rows here to keep the legacy production endpoint usable after approval.
    for episode in list_episodes(session, adaptation_id):
        episode.status = "confirmed"
    session.flush()
    return record


def serialize_adaptation(record: StoryAdaptationRecord, *, session: Session | None = None) -> StoryAdaptationDraft:
    episodes = []
    if session is not None:
        for ep in list_episodes(session, record.adaptation_id):
            frames = [_serialize_frame(f) for f in list_frames(session, ep.episode_id)]
            episodes.append(_serialize_episode(ep, frames))
    return StoryAdaptationDraft(
        source_id=record.source_id or "",
        story_key=record.source_id or "",
        title_zh="",
        title_en="",
        age_range=record.age_range,
        narration_language=record.narration_language,
        pacing_preference=record.pacing_preference,
        episode_strategy=getattr(record, "episode_strategy", "single_story") or "single_story",
        story_quality_contract_version=getattr(record, "story_quality_contract_version", "legacy") or "legacy",
        story_fact_ledger=[
            StoryFactLedgerEntry(**item) for item in (getattr(record, "story_fact_ledger_json", []) or [])
        ],
        narrative_bridges=[NarrativeBridge(**item) for item in (getattr(record, "narrative_bridges_json", []) or [])],
        scene_beats=[StorySceneBeat(**item) for item in (getattr(record, "scene_beats_json", []) or [])],
        character_lifecycle_ledger=[
            CharacterLifecycleEntry(**item) for item in (getattr(record, "character_lifecycle_ledger_json", []) or [])
        ],
        independent_review=IndependentReviewResult(**(getattr(record, "independent_review_json", {}) or {})),
        full_synopsis=record.full_synopsis,
        character_bible=[AdaptationCharacter(**c) for c in (record.character_bible_json or [])],
        story_map=[StoryMapNode(**n) for n in (record.story_map_json or [])],
        narrative_beats=[NarrativeBeat(**n) for n in (getattr(record, "narrative_beats_json", []) or [])],
        fidelity_result=dict(getattr(record, "fidelity_result_json", {}) or {}),
        source_beat_coverage=dict(record.source_beat_coverage_json or {}),
        quality_result=dict(record.quality_result_json or {}),
        prompt_version=record.prompt_version,
        model_config_snapshot=dict(record.model_config_snapshot_json or {}),
        story_contract_snapshot=dict(getattr(record, "story_contract_snapshot_json", {}) or {}),
        visual_bible=dict(getattr(record, "visual_bible_json", {}) or {}),
        generation_diagnostics=dict(getattr(record, "generation_diagnostics_json", {}) or {}),
        episodes=episodes,
        plan_hash=record.plan_hash,
        source_version_id=record.source_version_id,
        planning_prompt_versions=dict(getattr(record, "planning_prompt_versions_json", {}) or {}),
        review_result=dict(getattr(record, "review_result_json", {}) or {}),
    )


def _serialize_episode(record: StoryEpisodeRecord, frames: list[StoryboardFrameDraft]) -> StoryEpisodeDraft:
    return StoryEpisodeDraft(
        episode_no=record.episode_no,
        title=record.title,
        start_story_beat_id=record.start_story_beat_id,
        end_story_beat_id=record.end_story_beat_id,
        summary=record.summary,
        opening_state=dict(record.opening_state_json or {}),
        closing_state=dict(record.closing_state_json or {}),
        ending_type=FairyTaleEndingType(record.ending_type),
        is_final_episode=bool(record.is_final_episode),
        estimated_duration_seconds=record.estimated_duration_seconds,
        estimated_image_count=record.estimated_image_count,
        estimated_cost_json=dict(record.estimated_cost_json or {}),
        episode_hash=record.episode_hash,
        frames=frames,
    )


def _serialize_frame(record: StoryboardFrameRecord) -> StoryboardFrameDraft:
    image_prompt = None
    if record.image_prompt_json:
        image_prompt = StoryboardImagePrompt(**record.image_prompt_json)
    tts_style = None
    if record.tts_style_json:
        tts_style = TtsStyle(**record.tts_style_json)
    quality_checks = dict(record.quality_checks_json or {})
    character_contract = dict(quality_checks.get("character_contract") or {})
    return StoryboardFrameDraft(
        frame_no=record.frame_no,
        story_beat_id=record.story_beat_id,
        narrative_beat_id=getattr(record, "narrative_beat_id", "") or "",
        dramatic_function=getattr(record, "dramatic_function", "") or "",
        source_beat_ids=list(getattr(record, "source_beat_ids_json", []) or []),
        source_fact_ids=list(getattr(record, "source_fact_ids_json", []) or []),
        narrative_bridge_ids=list(getattr(record, "narrative_bridge_ids_json", []) or []),
        shot_purpose=getattr(record, "shot_purpose", "") or "",
        visible_characters=list(getattr(record, "visible_characters_json", []) or []),
        forbidden_characters=list(getattr(record, "forbidden_characters_json", []) or []),
        required_character_ids=list(character_contract.get("required_character_ids") or []),
        forbidden_character_ids=list(character_contract.get("forbidden_character_ids") or []),
        named_actor_ids=list(character_contract.get("named_actor_ids") or []),
        background_extras=str(character_contract.get("background_extras") or "none"),
        scene_role=str(character_contract.get("scene_role") or ""),
        continuity_anchors=dict(getattr(record, "continuity_anchors_json", {}) or {}),
        causal_link=dict(getattr(record, "causal_link_json", {}) or {}),
        emotional_transition=dict(getattr(record, "emotional_transition_json", {}) or {}),
        character_state=dict(getattr(record, "character_state_json", {}) or {}),
        characters_on_screen=list(record.characters_on_screen_json or []),
        location=record.location,
        props=list(record.props_json or []),
        visual_action=record.visual_action,
        emotional_state=record.emotional_state,
        narration=record.narration,
        dialogue_segments=[DialogueSegment(**d) for d in (record.dialogue_segments_json or [])],
        subtitle_text=record.subtitle_text,
        camera_direction=record.camera_direction,
        image_prompt=image_prompt,
        tts_style=tts_style,
        previous_state=dict(record.previous_state_json or {}),
        next_state=dict(record.next_state_json or {}),
        quality_checks=quality_checks,
        narration_word_count=getattr(record, "narration_word_count", 0) or 0,
        dialogue_word_count=getattr(record, "dialogue_word_count", 0) or 0,
        visual_constraints=dict(getattr(record, "visual_constraints_json", {}) or {}),
        quality_result=dict(getattr(record, "quality_result_json", {}) or {}),
    )


__all__ = [
    "confirm_adaptation",
    "create_story_adaptation",
    "draft_version_for_project",
    "get_adaptation_by_id",
    "get_latest_adaptation",
    "is_plan_stale",
    "list_episodes",
    "list_frames",
    "serialize_adaptation",
    "serialize_source",
    "upsert_fairy_tale_source",
]
