from __future__ import annotations

from pydantic import ValidationError
import pytest

from taletoon.picturebook.fairy_tale_models import (
    CharacterLifecycleEntry,
    FairyTaleEndingType,
    IndependentReviewResult,
    NarrativeBridge,
    StoryAdaptationDraft,
    StoryboardFrameDraft,
    StoryEpisodeDraft,
    StoryFactLedgerEntry,
    StorySceneBeat,
)


def test_story_quality_v3_requires_traceable_narrative_bridge() -> None:
    with pytest.raises(ValidationError, match="source_fact_ids"):
        NarrativeBridge(
            bridge_id="bridge_1",
            expansion_reason="show_reaction",
            text="The prince pauses in surprise.",
            source_fact_ids=[],
        )


def test_story_quality_v3_models_round_trip() -> None:
    fact = StoryFactLedgerEntry(fact_id="arrival", text="访客来到宴会", order=1)
    bridge = NarrativeBridge(
        bridge_id="bridge_1",
        expansion_reason="establish_location",
        text="宴会厅灯火通明。",
        source_fact_ids=[fact.fact_id],
    )
    beat = StorySceneBeat(
        beat_id="scene_1",
        scene_purpose="establishing",
        source_fact_ids=[fact.fact_id],
        narrative_bridge_ids=[bridge.bridge_id],
        location="宴会厅",
        visible_action="宾客回头看向入口",
        emotional_before="平静",
        emotional_after="好奇",
        entry_state={"visitor_present": False},
        exit_state={"visitor_present": False},
    )
    lifecycle = CharacterLifecycleEntry(character_id="visitor", lifecycle_state="active", beat_id=beat.beat_id)
    review = IndependentReviewResult(blocked=False, issues=[], reviewed_fact_ids=[fact.fact_id])
    assert StoryFactLedgerEntry.model_validate(fact.model_dump()) == fact
    assert NarrativeBridge.model_validate(bridge.model_dump()) == bridge
    assert StorySceneBeat.model_validate(beat.model_dump()) == beat
    assert CharacterLifecycleEntry.model_validate(lifecycle.model_dump()) == lifecycle
    assert IndependentReviewResult.model_validate(review.model_dump()) == review


def _minimal_adaptation_payload() -> dict:
    return {
        "source_id": "three_little_pigs",
        "story_key": "three_little_pigs",
        "title_zh": "三只小猪",
        "title_en": "The Three Little Pigs",
        "source_family": "格林童话改编",
        "age_range": "3-5",
        "narration_language": "en",
        "pacing_preference": "auto",
        "full_synopsis": "三只小猪离家、选择材料、狼来袭、合作建砖屋并温暖收场。",
        "character_bible": [
            {"character_id": "pig_1", "name": "Pip", "goal": "想住得舒服。", "role": "builder"},
            {"character_id": "pig_3", "name": "Pippo", "goal": "想住得安全。", "role": "builder"},
            {"character_id": "wolf", "name": "Wolf", "goal": "想吃东西并休息。", "role": "visitor"},
        ],
        "story_map": [
            {"beat_id": "leave_home", "summary": "三只小猪离家。", "order": 1},
            {"beat_id": "material_choice", "summary": "三只小猪选择材料。", "order": 2},
            {"beat_id": "brick_result", "summary": "砖屋挡住狼。", "order": 7},
            {"beat_id": "warm_ending", "summary": "温暖收场。", "order": 8},
        ],
        "source_beat_coverage": {"covered": ["leave_home", "brick_result"], "missing": []},
        "quality_result": {"blocked": False, "issues": []},
        "source_beats": [
            {"beat_id": "leave_home", "summary": "三只小猪离家，选择各自建房方向。", "required": True},
            {"beat_id": "material_choice", "summary": "三只小猪选择稻草、木头和砖块。", "required": True},
            {"beat_id": "wolf_appears", "summary": "狼出现，吹倒稻草屋。", "required": True},
            {"beat_id": "straw_failure", "summary": "稻草屋受挫，小猪逃向木屋。", "required": True},
            {"beat_id": "stick_failure", "summary": "木屋受挫，小猪决定合作。", "required": True},
            {"beat_id": "cooperation", "summary": "小猪一起建砖屋。", "required": True},
            {"beat_id": "brick_result", "summary": "砖屋挡住狼，计划成功。", "required": True},
            {"beat_id": "warm_ending", "summary": "小猪与疲惫的狼温暖收场。", "required": True},
        ],
        "characters": [
            {"character_id": "pig_1", "name": "Pip", "goal": "想住得舒服。", "role": "builder"},
            {"character_id": "wolf", "name": "Wolf", "goal": "想吃东西并休息。", "role": "visitor"},
        ],
        "episodes": [
            {**_minimal_episode_payload()},
            {
                **_minimal_episode_payload(),
                "episode_no": 2,
                "title": "狼来袭与温暖收场",
                "start_story_beat_id": "wolf_appears",
                "end_story_beat_id": "warm_ending",
                "summary": "狼吹倒两座屋，小猪合作建砖屋并温暖收场。",
                "opening_state": {"wolf_present": True, "pigs_together": False},
                "closing_state": {"wolf_present": True, "pigs_together": True, "safe": True},
                "ending_type": FairyTaleEndingType.FINAL_RESOLUTION,
                "is_final_episode": True,
            },
        ],
    }


def _minimal_episode_payload() -> dict:
    return {
        "episode_no": 1,
        "title": "离家与材料选择",
        "start_story_beat_id": "leave_home",
        "end_story_beat_id": "material_choice",
        "summary": "三只小猪离家并选择建筑材料。",
        "opening_state": {"pigs_together": True, "wolf_present": False},
        "closing_state": {"pigs_together": True, "wolf_present": False, "materials_chosen": True},
        "ending_type": FairyTaleEndingType.PHASE_RESOLUTION,
        "estimated_duration_seconds": 45,
        "estimated_image_count": 6,
        "estimated_cost_json": {"image_cost": 6, "tts_cost": 1},
    }


def _minimal_frame_payload() -> dict:
    return {
        "frame_no": 1,
        "story_beat_id": "leave_home",
        "characters_on_screen": [{"character_id": "pig_1", "action": "挥手告别"}],
        "location": "村庄外的路口",
        "props": ["包袱", "地图"],
        "visual_action": "三只小猪背着小包袱，在路口挥手告别。",
        "emotional_state": "期待又紧张",
        "narration": "Three little pigs left home together.",
        "dialogue_segments": [{"speaker": "pig_1", "text": "Let us build our own houses."}],
        "subtitle_text": "三只小猪一起离家。",
        "camera_direction": "中景跟拍，柔和阳光。",
        "image_prompt": {
            "prompt": "soft preschool storybook illustration, three pigs at a crossroads",
            "negative": "no scary detail",
        },
        "tts_style": {"voice": "narrator", "speed": 0.95},
        "previous_state": {"pigs_together": False},
        "next_state": {"pigs_together": True},
        "quality_checks": {"visual_action": True, "age_appropriate": True},
    }


def test_story_adaptation_draft_minimal_legal_json_round_trips() -> None:
    payload = _minimal_adaptation_payload()
    draft = StoryAdaptationDraft.model_validate(payload)
    assert draft.source_id == "three_little_pigs"
    assert draft.episodes[0].opening_state
    assert draft.episodes[-1].is_final_episode
    round = draft.model_dump()
    again = StoryAdaptationDraft.model_validate(round)
    assert again == draft


def test_episode_draft_has_start_end_states_and_ending_type() -> None:
    episode = StoryEpisodeDraft.model_validate(_minimal_episode_payload())
    assert episode.opening_state and episode.closing_state
    assert episode.ending_type is FairyTaleEndingType.PHASE_RESOLUTION


def test_episode_without_final_resolution_when_required_blocks() -> None:
    # An adaptation that declares a final episode must end in final_resolution;
    # an episode that is *not* final is free to use phase_resolution/cliffhanger.
    payload = _minimal_episode_payload()
    payload["is_final_episode"] = True
    payload["ending_type"] = FairyTaleEndingType.CLIFFHANGER
    with pytest.raises(ValidationError):
        StoryEpisodeDraft.model_validate(payload)


def test_adaptation_rejects_duplicate_beats() -> None:
    payload = _minimal_adaptation_payload()
    payload["source_beats"] = payload["source_beats"] + [
        {"beat_id": "leave_home", "summary": "重复节点。", "required": True},
    ]
    with pytest.raises(ValidationError):
        StoryAdaptationDraft.model_validate(payload)


def test_frame_rejects_empty_visual_action_and_empty_dialogue() -> None:
    payload = _minimal_frame_payload()
    bad_action = {**payload, "visual_action": "   "}
    with pytest.raises(ValidationError):
        StoryboardFrameDraft.model_validate(bad_action)
    bad_dialogue = {**payload, "dialogue_segments": [{"speaker": "pig_1", "text": ""}]}
    with pytest.raises(ValidationError):
        StoryboardFrameDraft.model_validate(bad_dialogue)


def test_adaptation_rejects_no_final_resolution_episode() -> None:
    # An adaptation must have exactly one final episode ending in final_resolution.
    payload = _minimal_adaptation_payload()
    payload["episodes"] = [
        {**_minimal_episode_payload(), "is_final_episode": False, "ending_type": FairyTaleEndingType.PHASE_RESOLUTION},
    ]
    with pytest.raises(ValidationError):
        StoryAdaptationDraft.model_validate(payload)
