from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401  ensure models registered
from taletoon.picturebook.fairy_tale_models import (
    FairyTaleEndingType,
    StoryAdaptationDraft,
)
from taletoon.picturebook.fairy_tale_repositories import (
    confirm_adaptation,
    create_story_adaptation,
    get_latest_adaptation,
    is_plan_stale,
    serialize_adaptation,
)


def _session() -> Session:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _adaptation(version: int = 1, plan_hash: str | None = None) -> StoryAdaptationDraft:
    return StoryAdaptationDraft.model_validate(
        {
            "source_id": "three_little_pigs",
            "story_key": "three_little_pigs",
            "title_zh": "三只小猪",
            "title_en": "The Three Little Pigs",
            "age_range": "3-5",
            "narration_language": "en",
            "pacing_preference": "auto",
            "full_synopsis": "三只小猪离家到温暖收场。",
            "character_bible": [{"character_id": "pig_1", "name": "Pip", "goal": "住得舒服", "role": "builder"}],
            "story_map": [
                {"beat_id": "leave_home", "summary": "离家", "order": 1},
                {"beat_id": "warm_ending", "summary": "温暖收场", "order": 8},
            ],
            "episodes": [
                {
                    "episode_no": 1,
                    "title": "离家与材料选择",
                    "start_story_beat_id": "leave_home",
                    "end_story_beat_id": "material_choice",
                    "summary": "离家并选材。",
                    "opening_state": {"pigs_together": True},
                    "closing_state": {"pigs_together": True, "materials_chosen": True},
                    "ending_type": FairyTaleEndingType.PHASE_RESOLUTION,
                },
                {
                    "episode_no": 2,
                    "title": "狼来袭与温暖收场",
                    "start_story_beat_id": "wolf_appears",
                    "end_story_beat_id": "warm_ending",
                    "summary": "合作建砖屋并温暖收场。",
                    "opening_state": {"wolf_present": True},
                    "closing_state": {"safe": True},
                    "ending_type": FairyTaleEndingType.FINAL_RESOLUTION,
                    "is_final_episode": True,
                    "frames": [
                        {
                            "frame_no": 1,
                            "story_beat_id": "wolf_appears",
                            "visual_action": "狼出现并吹气。",
                            "narration": "The wolf arrived.",
                            "dialogue_segments": [{"speaker": "wolf", "text": "Let me in."}],
                            "subtitle_text": "狼来了。",
                            "camera_direction": "中景",
                            "image_prompt": {"prompt": "wolf at door", "negative": "no blood"},
                            "tts_style": {"voice": "narrator", "speed": 1.0},
                            "previous_state": {"wolf_present": False},
                            "next_state": {"wolf_present": True},
                            "dramatic_function": "threat_reveal",
                            "character_state": {"wolf": "hungry"},
                        }
                    ],
                },
            ],
            "source_beats": [
                {"beat_id": "leave_home", "summary": "离家", "required": True},
            ],
            "quality_result": {"blocked": False},
            "source_beat_coverage": {"covered": ["leave_home"], "missing": []},
            "prompt_version": "fairy_tale_v2_adaptation_v1",
        }
    ).model_copy(update={"plan_hash": plan_hash} if plan_hash else {})


def test_create_and_read_adaptation_preserves_order_hash_status() -> None:
    session = _session()
    try:
        created = create_story_adaptation(
            session, project_id="proj-1", draft=_adaptation(version=1), plan_hash="hash-a"
        )
        assert created.version == 1
        assert created.status == "draft"
        assert created.plan_hash == "hash-a"

        latest = get_latest_adaptation(session, "proj-1")
        assert latest is not None
        assert latest.version == 1
        serialized = serialize_adaptation(latest, session=session)
        assert serialized.episodes[0].episode_no == 1
        assert serialized.episodes[1].frames[0].visual_action == "狼出现并吹气。"
        assert serialized.episodes[1].frames[0].dramatic_function == "threat_reveal"
        assert serialized.episodes[1].frames[0].character_state["wolf"] == "hungry"
        assert serialized.episodes[-1].is_final_episode is True
        assert created.plan_status == "draft"
        assert created.plan_revision_no == 1
    finally:
        session.close()


def test_create_adaptation_persists_source_and_planning_metadata() -> None:
    session = _session()
    try:
        draft = _adaptation().model_copy(
            update={
                "source_version_id": "slv_seed_three_little_pigs",
                "planning_prompt_versions": {"adaptation": "a1", "episode": "e1", "storyboard": "s1"},
                "review_result": {"blocked": False, "review_version": "r1"},
            }
        )
        record = create_story_adaptation(session, project_id="proj-meta", draft=draft, plan_hash="hash-meta")
        assert record.source_version_id == "slv_seed_three_little_pigs"
        assert record.planning_prompt_versions_json["episode"] == "e1"
        assert record.review_result_json["blocked"] is False
    finally:
        session.close()


def test_new_version_keeps_old_and_marks_stale() -> None:
    session = _session()
    try:
        create_story_adaptation(
            session, project_id="proj-2", draft=_adaptation(version=1), plan_hash="hash-1", confirmed=True
        )
        create_story_adaptation(session, project_id="proj-2", draft=_adaptation(version=2), plan_hash="hash-2")

        latest = get_latest_adaptation(session, "proj-2")
        assert latest is not None
        assert latest.version == 2
        assert latest.status == "draft"
        # old confirmed version still present and considered stale vs latest hash
        assert is_plan_stale(session, "proj-2", "hash-1") is True
        assert is_plan_stale(session, "proj-2", "hash-2") is False
        old = session.query(type(latest)).filter_by(adaptation_id=latest.adaptation_id).one()
        assert old.plan_status == "draft"
    finally:
        session.close()


def test_serialize_adaptation_round_trips_json() -> None:
    session = _session()
    try:
        create_story_adaptation(
            session,
            project_id="proj-3",
            draft=_adaptation(version=1),
            plan_hash="hash-x",
        )
        latest = get_latest_adaptation(session, "proj-3")
        serialized = serialize_adaptation(latest, session=session)
        # round-trip back into the pydantic model
        again = StoryAdaptationDraft.model_validate(serialized.model_dump())
        assert again.episodes[-1].ending_type is FairyTaleEndingType.FINAL_RESOLUTION
        assert again.episodes[1].frames[0].dialogue_segments[0].speaker == "wolf"
    finally:
        session.close()


def test_confirm_adaptation_freezes_plan_status() -> None:
    session = _session()
    try:
        from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation

        record = create_story_adaptation(
            session, project_id="proj-freeze", draft=_adaptation(), plan_hash="hash-freeze"
        )
        confirmed = confirm_adaptation(session, record.adaptation_id)
        assert confirmed is not None
        assert confirmed.status == "confirmed"
        assert confirmed.plan_status == "frozen"
        assert confirmed.plan_revision_no == 1
    finally:
        session.close()


def test_confirm_adaptation_replaces_stale_quality_result() -> None:
    session = _session()
    try:
        record = create_story_adaptation(
            session, project_id="proj-quality", draft=_adaptation(), plan_hash="hash-quality"
        )
        record.quality_result_json = {"blocked": True, "issues": [{"code": "stale"}]}

        confirmed = confirm_adaptation(
            session,
            record.adaptation_id,
            quality_result={"blocked": False, "issues": []},
        )

        assert confirmed is not None
        assert confirmed.quality_result_json == {"blocked": False, "issues": []}
    finally:
        session.close()
