from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import PicturebookPage, PicturebookProject, StoryEpisodeRecord
from taletoon.picturebook.fairy_tale_models import StoryAdaptationDraft
from taletoon.picturebook.fairy_tale_production import (
    EpisodeNotConfirmedError,
    episode_is_production_ready,
    map_episode_to_pages,
)
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan
from tests.conftest import ensure_approved_fairy_tale_catalog, fairy_tale_planning_chat


def _session() -> Session:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _confirmed_plan(session: Session, project_id: str = "ft-proj") -> tuple[str, str, StoryAdaptationDraft]:
    ensure_approved_fairy_tale_catalog(session)
    session.add(
        PicturebookProject(
            project_id=project_id,
            title="三只小猪",
            target_word="",
            age_range="3-5",
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            aspect_ratio="9:16",
            status="draft",
        )
    )
    session.flush()
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
    plan = build_episode_plan(
        draft,
        pacing_preference="serial",
        chat_json_fn=fairy_tale_planning_chat(draft, serial=True),
    )
    from taletoon.picturebook.fairy_tale_service import compute_plan_hash

    record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=compute_plan_hash(plan))
    confirm_adaptation(session, record.adaptation_id)
    for episode in session.query(StoryEpisodeRecord).filter_by(adaptation_id=record.adaptation_id).all():
        episode.status = "confirmed"
    session.flush()
    return record.adaptation_id, plan.episodes[0].episode_no, plan


def test_map_episode_to_pages_preserves_episode_frame_hash_narration(session=None) -> None:
    session = session or _session()
    try:
        adaptation_id, ep_no, plan = _confirmed_plan(session)
        pages = map_episode_to_pages(session, project_id="ft-proj", adaptation_id=adaptation_id, episode_no=ep_no)
        assert pages
        for page in pages:
            data = page.data or {}
            assert data.get("episode_id") or data.get("fairy_tale_episode_no")
            assert data.get("plan_hash")
            assert page.english_sentence or page.tts_text or page.action_prompt
            assert page.visual_prompt
            assert "dramatic_function" in data
            assert "character_state" in data
        # pages within an episode keep their in-episode order
        assert [p.page_no for p in pages] == sorted(p.page_no for p in pages)
        assert all(
            (current.data or {}).get("next_state") == (following.data or {}).get("previous_state")
            for current, following in zip(pages, pages[1:], strict=False)
        )
    finally:
        session.close()


def test_unconfirmed_episode_cannot_be_mapped() -> None:
    session = _session()
    try:
        # build adaptation but do NOT confirm
        session.add(
            PicturebookProject(
                project_id="ft-proj2",
                title="x",
                target_word="",
                age_range="3-5",
                template_id="fairy_tale_comic_v2",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                aspect_ratio="9:16",
                status="draft",
            )
        )
        session.flush()
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
        plan = build_episode_plan(
            draft,
            pacing_preference="serial",
            chat_json_fn=fairy_tale_planning_chat(draft, serial=True),
        )
        from taletoon.picturebook.fairy_tale_service import compute_plan_hash

        record = create_story_adaptation(session, project_id="ft-proj2", draft=plan, plan_hash=compute_plan_hash(plan))
        session.flush()
        import pytest

        with pytest.raises(EpisodeNotConfirmedError):
            map_episode_to_pages(
                session,
                project_id="ft-proj2",
                adaptation_id=record.adaptation_id,
                episode_no=plan.episodes[0].episode_no,
            )
    finally:
        session.close()


def test_quality_blocked_episode_not_mapped() -> None:
    session = _session()
    try:
        # A confirmed adaptation whose underlying plan is blocked cannot be mapped.
        # We simulate by confirming then tampering the draft to drop a required beat.
        adaptation_id, ep_no, plan = _confirmed_plan(session, project_id="ft-block")
        # Mark adaptation quality blocked by setting quality_result_json blocked=True
        from taletoon.db.models import StoryAdaptationRecord

        rec = session.query(StoryAdaptationRecord).filter_by(adaptation_id=adaptation_id).one()
        rec.quality_result_json = {"blocked": True, "issues": [{"code": "coverage.missing_source_beat"}]}
        session.flush()
        import pytest

        with pytest.raises(EpisodeNotConfirmedError):
            map_episode_to_pages(session, project_id="ft-block", adaptation_id=adaptation_id, episode_no=ep_no)
    finally:
        session.close()


def test_draft_episode_is_not_production_ready() -> None:
    session = _session()
    try:
        adaptation_id, ep_no, _plan = _confirmed_plan(session, project_id="ft-draft-episode")
        episode = session.query(StoryEpisodeRecord).filter_by(adaptation_id=adaptation_id, episode_no=ep_no).one()
        episode.status = "draft"
        session.flush()

        assert (
            episode_is_production_ready(
                session,
                project_id="ft-draft-episode",
                adaptation_id=adaptation_id,
                episode_no=ep_no,
            )
            is False
        )
    finally:
        session.close()


def test_other_episodes_pages_not_generated_when_scoped() -> None:
    session = _session()
    try:
        adaptation_id, ep_no, plan = _confirmed_plan(session, project_id="ft-scope")
        # serial plan has >=2 episodes; map only episode 1
        first_pages = map_episode_to_pages(session, project_id="ft-scope", adaptation_id=adaptation_id, episode_no=1)
        # pages exist only for episode 1
        all_pages = session.query(PicturebookPage).filter_by(project_id="ft-scope").all()
        assert {p.page_id for p in first_pages} == {p.page_id for p in all_pages}
        assert all((p.data or {}).get("fairy_tale_episode_no") == 1 for p in all_pages)
    finally:
        session.close()
