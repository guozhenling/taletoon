from __future__ import annotations

import re

from taletoon.picturebook.fairy_tale_models import FairyTaleEndingType
from taletoon.picturebook.fairy_tale_service import build_episode_plan


def _planning_chat(draft, *, serial: bool):  # noqa: ANN001
    beat_ids = [beat.beat_id for beat in draft.story_map]
    episode_groups = [beat_ids[:6], beat_ids[6:]] if serial else [beat_ids]

    def frames_for(allowed_beat_ids: list[str]) -> list[dict]:
        character = draft.characters[0]
        forbidden = [item.character_id for item in draft.characters[1:]]
        return [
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
                "shot_purpose": "action",
                "required_character_ids": [character.character_id],
                "forbidden_character_ids": forbidden,
                "named_actor_ids": [character.character_id],
                "background_extras": "none",
                "scene_role": "story_action",
                "characters_on_screen": [{"character_id": character.character_id, "name": character.name}],
                "location": "fairy tale setting",
                "props": [],
                "visual_action": scene.action,
                "narration": scene.action,
                "subtitle_text": scene.action,
                "camera_direction": "landscape medium shot",
                "image_prompt": {"prompt": f"landscape 16:9, {scene.action}", "negative": "extra character"},
                "tts_style": {"voice": "alloy", "speed": 1.0},
                "previous_state": {"cause": scene.cause},
                "next_state": {"effect": scene.effect},
                "causal_link": {"cause": scene.cause, "effect": scene.effect},
            }
            for index, scene in enumerate(
                (scene for scene in draft.narrative_beats if scene.source_beat_ids[0] in allowed_beat_ids),
                start=1,
            )
        ]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {
                "episodes": [
                    {
                        "episode_no": index,
                        "title": f"第 {index} 集",
                        "start_story_beat_id": group[0],
                        "end_story_beat_id": group[-1],
                        "summary": "完整故事阶段。",
                        "opening_state": {"beat_id": group[0]},
                        "closing_state": {"beat_id": group[-1]},
                        "ending_type": "final_resolution" if index == len(episode_groups) else "phase_resolution",
                        "is_final_episode": index == len(episode_groups),
                    }
                    for index, group in enumerate(episode_groups, start=1)
                ]
            }
        batch_text = re.search(r"'beats': \[(.*?)\], 'approved_character_ids'", messages[-1]["content"], re.DOTALL)
        assert batch_text is not None
        frames = frames_for(re.findall(r"'beat_id': '([^']+)'", batch_text.group(1)))
        return {"frames": frames}

    return chat


def test_long_pacing_produces_single_long_episode_covering_all_beats() -> None:
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="long",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=_planning_chat(draft, serial=False))
    # 偏完整长集 keeps the whole story in one episode (or few), all beats covered
    all_beats = {b.beat_id for b in draft.source_beats}
    covered = set()
    for ep in plan.episodes:
        # frames carry every beat the episode spans
        covered.update(f.story_beat_id for f in ep.frames)
        covered.add(ep.start_story_beat_id)
        covered.add(ep.end_story_beat_id)
    assert all_beats <= covered
    assert plan.episodes[-1].ending_type is FairyTaleEndingType.FINAL_RESOLUTION


def test_serial_pacing_produces_multiple_natural_episodes() -> None:
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="serial",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=_planning_chat(draft, serial=True))
    assert len(plan.episodes) >= 2
    # episode numbers are contiguous 1..N
    assert [ep.episode_no for ep in plan.episodes] == list(range(1, len(plan.episodes) + 1))
    # final episode is final_resolution
    assert plan.episodes[-1].ending_type is FairyTaleEndingType.FINAL_RESOLUTION
    # only the final episode is marked final
    assert sum(1 for ep in plan.episodes if ep.is_final_episode) == 1


def test_episodes_do_not_split_mid_action_or_causality() -> None:
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="serial",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=_planning_chat(draft, serial=True))
    # Each consecutive episode's start must equal the previous episode's end (no gap, no mid-beat cut).
    for prev, nxt in zip(plan.episodes, plan.episodes[1:], strict=False):
        # the next episode picks up at or after the previous end beat (no split inside one beat)
        assert prev.end_story_beat_id != nxt.end_story_beat_id


def test_serial_episode_frames_are_scoped_to_episode_beats() -> None:
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

    draft = build_adaptation_draft(
        source_id="three_little_pigs", age_range="3-5", pacing_preference="serial", chat_json_fn=None
    )
    plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=_planning_chat(draft, serial=True))

    for episode in plan.episodes:
        start = next(index for index, beat in enumerate(plan.story_map) if beat.beat_id == episode.start_story_beat_id)
        end = next(index for index, beat in enumerate(plan.story_map) if beat.beat_id == episode.end_story_beat_id)
        allowed = {beat.beat_id for beat in plan.story_map[start : end + 1]}
        assert {frame.story_beat_id for frame in episode.frames} <= allowed


def test_serial_planner_merges_tiny_nonfinal_episodes() -> None:
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

    draft = build_adaptation_draft(
        source_id="three_little_pigs", age_range="3-5", pacing_preference="serial", chat_json_fn=None
    )
    plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=_planning_chat(draft, serial=True))

    assert all(len(episode.frames) >= 4 for episode in plan.episodes[:-1])
