from taletoon.picturebook.fairy_tale_review_service import review_plan
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan


def _planning_chat(draft):  # noqa: ANN001
    beat_ids = [beat.beat_id for beat in draft.story_map]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        character = draft.characters[0]
        return {
            "frames": [
                {
                    "frame_no": index,
                    "story_beat_id": scene.source_beat_ids[0],
                    "narrative_beat_id": scene.narrative_beat_id,
                    "source_beat_ids": list(scene.source_beat_ids),
                    "source_fact_ids": list(scene.source_beat_ids),
                    "narrative_bridge_ids": [
                        bridge.bridge_id
                        for bridge in draft.narrative_bridges
                        if scene.source_beat_ids[0] in bridge.source_fact_ids
                    ],
                    "required_character_ids": [character.character_id],
                    "forbidden_character_ids": [],
                    "named_actor_ids": [character.character_id],
                    "background_extras": "none",
                    "scene_role": "story_action",
                    "characters_on_screen": [{"character_id": character.character_id, "name": character.name}],
                    "visible_characters": [character.character_id],
                    "location": "fairy tale setting",
                    "visual_action": scene.action,
                    "narration": scene.action,
                    "subtitle_text": scene.action,
                    "camera_direction": "landscape medium shot",
                    "image_prompt": {"prompt": "landscape 16:9", "negative": "extra character"},
                    "tts_style": {"voice": "alloy", "speed": 1.0},
                    "previous_state": {"cause": scene.cause},
                    "next_state": {"effect": scene.effect},
                    "causal_link": {"cause": scene.cause, "effect": scene.effect},
                }
                for index, scene in enumerate(draft.narrative_beats, start=1)
            ]
        }

    return chat


def test_independent_review_reports_blocked_no_llm_plan_without_indexing_episodes() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=None)

    result = review_plan(plan)

    assert result.blocked is True
    assert result.issues[0].code == "storyboard_llm_failed"
    assert result.checked_frame_count == 0


def test_independent_review_blocks_missing_frame_causal_link() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_planning_chat(draft))
    frame = plan.episodes[0].frames[0].model_copy(update={"causal_link": {}})
    episode = plan.episodes[0].model_copy(update={"frames": [frame, *plan.episodes[0].frames[1:]]})

    result = review_plan(plan.model_copy(update={"episodes": [episode]}))

    assert result.blocked is True
    assert any(issue.code == "frame.missing_causal_chain" for issue in result.issues)


def test_independent_review_rechecks_plan_instead_of_reusing_stored_review() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_planning_chat(draft))
    stale_review = plan.independent_review.model_copy(update={"blocked": True, "issues": [{"code": "old"}]})

    result = review_plan(plan.model_copy(update={"independent_review": stale_review}))

    assert result.blocked is False
    assert result.issues == []
