"""童话漫画 v2 生产映射：把已确认分镜映射为既有 ``PicturebookPage`` 并按集提交生产。

非破坏性：不删除历史页面；新版本页面通过 ``data`` 中的 episode_id/frame_id/plan_hash 区分。
未确认、过期 hash 或质量阻断的剧集不能映射，也不能提交图片/TTS/视频任务。
"""

from __future__ import annotations

from typing import Any
import uuid

from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleVisualVersion,
    PicturebookPage,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
from taletoon.picturebook.fairy_tale_repositories import (
    get_adaptation_by_id,
    list_episodes,
    list_frames,
    serialize_adaptation,
)
from taletoon.picturebook.schemas import PageStatus
from taletoon.story_library.source_resolver import resolve_story_library_source


class EpisodeNotConfirmedError(RuntimeError):
    """Raised when an episode is unconfirmed, stale, or quality-blocked."""


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _assert_episode_ready(
    session: Session, *, project_id: str, adaptation_id: str, episode_no: int
) -> tuple[StoryAdaptationRecord, StoryEpisodeRecord]:
    record = get_adaptation_by_id(session, adaptation_id)
    if record is None or record.project_id != project_id:
        raise EpisodeNotConfirmedError("adaptation 不属于该项目或不存在")
    if record.status != "confirmed":
        raise EpisodeNotConfirmedError("改编尚未确认，不能生产")
    # quality gate
    draft = serialize_adaptation(record, session=session)
    # Adaptation rows intentionally store the approved planning contract, while
    # the immutable source character ledger remains versioned in Story Library.
    # Reattach it before production revalidation so persisted contracts keep the
    # same canonical character and alias resolution as their approved source.
    source = resolve_story_library_source(
        session,
        record.source_id or "",
        approved_version_id=record.source_version_id or None,
    )
    if source is None:
        raise EpisodeNotConfirmedError("童话来源不存在，不能生产")
    draft = draft.model_copy(
        update={
            "source_beats": list(source.source_beats),
            "characters": list(source.characters),
            "story_contract_snapshot": dict(source.story_contract),
        }
    )
    quality = evaluate_adaptation_quality(draft)
    if quality["blocked"] or (record.quality_result_json or {}).get("blocked"):
        raise EpisodeNotConfirmedError("故事质量门禁未通过，不能生产")
    episodes = list_episodes(session, adaptation_id)
    ep = next((e for e in episodes if e.episode_no == episode_no), None)
    if ep is None:
        raise EpisodeNotConfirmedError(f"剧集 {episode_no} 不存在")
    if ep.status != "confirmed":
        raise EpisodeNotConfirmedError(f"剧集 {episode_no} 尚未确认，不能生产")
    return record, ep


def map_episode_to_pages(
    session: Session,
    *,
    project_id: str,
    adaptation_id: str,
    episode_no: int,
    visual_version_id: str | None = None,
) -> list[PicturebookPage]:
    """把单集已确认分镜映射为 ``PicturebookPage``（非破坏性，不删除既有页面）。

    保留 episode_id、frame_id、adaptation plan_hash、旁白、对白、字幕、画面 Prompt 与集内顺序。
    """
    record, ep = _assert_episode_ready(
        session, project_id=project_id, adaptation_id=adaptation_id, episode_no=episode_no
    )
    frames = list_frames(session, ep.episode_id)
    plan_hash = record.plan_hash
    design_sheets: dict[str, list[dict[str, Any]]] = {}
    if visual_version_id:
        visual = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, adaptation_id=adaptation_id, status="approved")
            .one_or_none()
        )
        if visual is None:
            raise EpisodeNotConfirmedError("角色视觉版本未确认，不能映射生产页")
        for sheet in session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=visual_version_id).all():
            design_sheets.setdefault(sheet.character_id, []).append(
                {
                    "form_key": sheet.form_key,
                    "design_spec": sheet.design_spec_json,
                    "asset_ids": sheet.asset_ids_json,
                }
            )

    created: list[PicturebookPage] = []
    for idx, frame in enumerate(frames, start=1):
        image_prompt = frame.image_prompt_json or {}
        dialogue = frame.dialogue_segments_json or []
        data: dict[str, Any] = {
            "fairy_tale_episode_no": ep.episode_no,
            "episode_id": ep.episode_id,
            "frame_id": frame.frame_id,
            "adaptation_id": adaptation_id,
            "visual_version_id": visual_version_id,
            "character_design_sheets": design_sheets,
            "plan_hash": plan_hash,
            "episode_hash": ep.episode_hash,
            "story_beat_id": frame.story_beat_id,
            "dramatic_function": frame.dramatic_function,
            "character_state": frame.character_state_json or {},
            "characters_on_screen": frame.characters_on_screen_json or [],
            "location": frame.location,
            "props": frame.props_json or [],
            "emotional_state": frame.emotional_state,
            "dialogue_segments": dialogue,
            "camera_direction": frame.camera_direction,
            "image_prompt": image_prompt,
            "tts_style": frame.tts_style_json or {},
            "previous_state": frame.previous_state_json or {},
            "next_state": frame.next_state_json or {},
            "quality_checks": frame.quality_checks_json or {},
            "source": "fairy_tale_comic_v2",
        }
        narration = frame.narration or " ".join(d.get("text", "") for d in dialogue if isinstance(d, dict))
        page = PicturebookPage(
            page_id=_id("ftpg"),
            project_id=project_id,
            page_no=idx,
            time_range=f"ep{ep.episode_no}-f{idx}",
            learning_goal=frame.story_beat_id,
            english_sentence=narration,
            chinese_gloss=str((frame.quality_checks_json or {}).get("subtitle_zh") or ""),
            tts_text=narration or frame.subtitle_text,
            visual_prompt=image_prompt.get("prompt", "") or frame.visual_action,
            camera_prompt=frame.camera_direction,
            action_prompt=frame.visual_action,
            negative_prompt=image_prompt.get("negative", ""),
            subtitle_position="bottom",
            status=PageStatus.PLANNED.value,
            data=data,
        )
        session.add(page)
        created.append(page)
    session.flush()
    return created


def page_ids_for_episode(session: Session, *, project_id: str, episode_no: int) -> list[str]:
    """Return existing page_ids for one episode (used to scope image/tts/video tasks)."""
    rows = session.query(PicturebookPage).filter_by(project_id=project_id).all()
    return [r.page_id for r in rows if (r.data or {}).get("fairy_tale_episode_no") == episode_no]


def episode_is_production_ready(session: Session, *, project_id: str, adaptation_id: str, episode_no: int) -> bool:
    try:
        _assert_episode_ready(session, project_id=project_id, adaptation_id=adaptation_id, episode_no=episode_no)
    except EpisodeNotConfirmedError:
        return False
    return True


__all__ = [
    "EpisodeNotConfirmedError",
    "episode_is_production_ready",
    "map_episode_to_pages",
    "page_ids_for_episode",
]
