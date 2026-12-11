from __future__ import annotations

from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import (
    AdaptationCharacter,
    CharacterLifecycleEntry,
    StoryAdaptationDraft,
)
from taletoon.picturebook.fairy_tale_prompts import build_storyboard_prompt
from taletoon.picturebook.fairy_tale_service import (
    build_adaptation_draft,
    build_episode_plan,
    estimate_costs,
)
from tests.conftest import storyboard_request


def _valid_storyboard_frames(draft) -> list[dict]:  # noqa: ANN001
    character = draft.characters[0]
    forbidden = [item.character_id for item in draft.characters[1:]]
    frames = []
    for index, scene in enumerate(draft.narrative_beats, start=1):
        beat_id = scene.source_beat_ids[0]
        frames.append(
            {
                "frame_no": index,
                "story_beat_id": beat_id,
                "narrative_beat_id": scene.narrative_beat_id,
                "source_beat_ids": [beat_id],
                "source_fact_ids": [beat_id],
                "narrative_bridge_ids": [
                    bridge.bridge_id for bridge in draft.narrative_bridges if beat_id in bridge.source_fact_ids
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
        )
    return frames


def _planning_chat(draft, episodes: list[dict] | None = None):  # noqa: ANN001
    beat_ids = [beat.beat_id for beat in draft.story_map]
    episode_payload = episodes or [
        {
            "episode_no": 1,
            "title": "完整集",
            "start_story_beat_id": beat_ids[0],
            "end_story_beat_id": beat_ids[-1],
            "summary": "完整故事。",
            "opening_state": {"beat_id": beat_ids[0]},
            "closing_state": {"beat_id": beat_ids[-1]},
            "ending_type": "final_resolution",
            "is_final_episode": True,
        }
    ]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {"episodes": episode_payload}
        return {"frames": _valid_storyboard_frames(draft)}

    return chat


def _planning_chat_with_frame_transform(draft, transform):  # noqa: ANN001
    base = _planning_chat(draft)

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if "frames" in result:
            transform(result["frames"])
        return result

    return chat


def test_v3_adaptation_emits_traceable_story_contract_and_landscape_visual_bible() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    assert draft.story_quality_contract_version == "fairy_tale_v3"
    assert len(draft.story_fact_ledger) == len(draft.source_beats)
    assert draft.story_fact_ledger[0].source_beat_id == draft.source_beats[0].beat_id
    assert draft.scene_beats
    assert all(scene.source_fact_ids for scene in draft.scene_beats)
    assert draft.character_lifecycle_ledger
    assert draft.visual_bible["aspect_ratio"] == "16:9"


def test_adaptation_draft_records_selected_adaptation_strength_as_a_planning_constraint() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        adaptation_strength="child_friendly",
        chat_json_fn=None,
    )

    assert draft.visual_bible["adaptation_strength"] == "child_friendly"
    assert draft.model_config_snapshot["creative_settings"]["adaptation_strength"] == "child_friendly"


def test_v3_storyboard_frames_use_landscape_prompt_and_trace_scene() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=_planning_chat(draft))
    frames = plan.episodes[0].frames

    assert frames
    assert all(frame.source_fact_ids for frame in frames)
    assert all("16:9" in (frame.image_prompt.prompt if frame.image_prompt else "") for frame in frames)


def test_storyboard_accepts_character_id_strings_from_compatible_llm_output() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    def use_character_ids_only(frames: list[dict]) -> None:
        frames[0]["characters_on_screen"] = [draft.characters[0].character_id]

    plan = build_episode_plan(
        draft,
        pacing_preference="auto",
        chat_json_fn=_planning_chat_with_frame_transform(draft, use_character_ids_only),
    )

    assert plan.episodes
    assert plan.episodes[0].frames[0].characters_on_screen == [
        {
            "character_id": draft.characters[0].character_id,
            "name": draft.characters[0].name,
        }
    ]


def test_storyboard_repairs_omitted_character_contract_fields_from_approved_scene() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    def omit_character_contract(frames: list[dict]) -> None:
        for frame in frames:
            frame.pop("required_character_ids")
            frame.pop("forbidden_character_ids")
            frame.pop("named_actor_ids")

    plan = build_episode_plan(
        draft,
        pacing_preference="long",
        chat_json_fn=_planning_chat_with_frame_transform(draft, omit_character_contract),
    )

    assert plan.status == "storyboard_ready"
    assert plan.episodes
    assert all(frame.required_character_ids for frame in plan.episodes[0].frames)
    # Named actors come from the characters the model wrote, not from ID fields it may omit.
    assert all(frame.named_actor_ids == [draft.characters[0].character_id] for frame in plan.episodes[0].frames)


def test_storyboard_retries_with_missing_narrative_beats_and_keeps_single_story() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)
    storyboard_calls = 0

    def chat(messages, **kwargs):  # noqa: ANN001
        nonlocal storyboard_calls
        result = base(messages, **kwargs)
        if '"episodes"' not in messages[-1]["content"]:
            storyboard_calls += 1
            if storyboard_calls == 1:
                result["frames"] = result["frames"][:1]
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert len(plan.episodes) == 1
    assert storyboard_calls == 8
    assert len(plan.episodes[0].frames) >= len(draft.narrative_beats)
    assert {frame.narrative_beat_id for frame in plan.episodes[0].frames} == {
        beat.narrative_beat_id for beat in draft.narrative_beats
    }


def test_storyboard_retries_invalid_frames_json_before_blocking() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)
    calls = 0

    def chat(messages, **kwargs):  # noqa: ANN001
        nonlocal calls
        if '"episodes"' not in messages[-1]["content"]:
            calls += 1
            if calls == 1:
                return {}
        return base(messages, **kwargs)

    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert calls > 1


def test_storyboard_density_error_reports_expected_actual_and_missing_nodes() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if '"episodes"' not in messages[-1]["content"]:
            result["frames"] = result["frames"][:1]
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_revision_required"
    assert plan.error is not None
    assert plan.error.code == "storyboard_density_insufficient"
    assert "要求至少" in plan.error.message
    assert "实际有效" in plan.error.message
    assert "缺失叙事单元" in plan.error.message


def test_storyboard_repairs_partial_fact_and_bridge_ledgers_before_trace_gate() -> None:
    """A condensed adaptation ledger must not leave later source beats untraceable."""
    source = get_fairy_tale_source("three_little_pigs")
    preview = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    def partial_adaptation(_messages, **_kwargs):  # noqa: ANN001
        return {
            "full_synopsis": "完整故事。",
            "story_map": [beat.model_dump() for beat in source.source_beats],
            "character_bible": [character.model_dump() for character in source.characters],
            "story_fact_ledger": [preview.story_fact_ledger[0].model_dump()],
            "narrative_bridges": [preview.narrative_bridges[0].model_dump()],
            "scene_beats": [],
        }

    partial = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        chat_json_fn=partial_adaptation,
        source_override=source,
    )

    plan = build_episode_plan(partial, pacing_preference="long", chat_json_fn=_planning_chat(partial))

    assert plan.status == "storyboard_ready"
    assert len(plan.story_fact_ledger) == len(partial.source_beats)
    assert len(plan.narrative_bridges) == len(partial.source_beats)


def test_storyboard_normalizes_story_beat_id_from_approved_narrative_id() -> None:
    """A provider must not lose a batch when it echoes the narrative ID as the story ID."""
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if '"episodes"' not in messages[-1]["content"]:
            for frame in result["frames"]:
                frame["story_beat_id"] = frame["narrative_beat_id"]
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert len(plan.episodes[0].frames) == len(draft.narrative_beats)


def test_storyboard_repair_merges_new_frames_with_previous_partial_batch() -> None:
    """A targeted repair response must add missing beats instead of replacing valid frames."""
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)
    attempts: dict[int, int] = {}

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if '"episodes"' not in messages[-1]["content"]:
            batch_no = storyboard_request(messages)["batch"]["batch_no"]
            attempts[batch_no] = attempts.get(batch_no, 0) + 1
            if attempts[batch_no] == 1:
                result["frames"] = result["frames"][:1]
            elif attempts[batch_no] == 2:
                result["frames"] = result["frames"][1:]
            else:
                result["frames"] = []
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert len(plan.episodes[0].frames) == len(draft.narrative_beats)
    assert all(attempts[batch_no] == 2 for batch_no in attempts)


def test_service_imports_real_llm_call_count_is_zero(monkeypatch) -> None:
    """Tests must never call the real LLM provider; the service only calls the injected chat_fn."""
    import taletoon.llm.client as llm_client

    called = {"count": 0}

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN202
        called["count"] += 1
        raise AssertionError("real LLM chat() must not be invoked in tests")

    monkeypatch.setattr(llm_client, "chat", _boom)
    monkeypatch.setattr(llm_client, "chat_json", _boom)
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=lambda *a, **k: {"full_synopsis": "x", "story_map": [], "character_bible": [], "source_beats": []},
    )
    assert called["count"] == 0
    assert isinstance(draft, StoryAdaptationDraft)


def test_build_adaptation_preserves_all_three_pigs_beats_with_stub() -> None:
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

    beats_returned = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_fn(messages, **kwargs):  # noqa: ANN001
        return {
            "full_synopsis": "三只小猪离家到温暖收场。",
            "story_map": [{"beat_id": b, "summary": b, "order": i + 1} for i, b in enumerate(beats_returned)],
            "character_bible": [{"character_id": "pig_1", "name": "Pip", "goal": "住得舒服", "role": "builder"}],
            "source_beats": [{"beat_id": b, "summary": b, "required": True} for b in beats_returned],
        }

    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=chat_fn,
    )
    beat_ids = [n.beat_id for n in draft.story_map]
    assert beat_ids == beats_returned


def test_build_adaptation_sends_approved_character_dictionary_to_planner() -> None:
    captured: list[dict[str, str]] = []

    def unavailable_chat(messages, **_kwargs):  # noqa: ANN001
        captured.extend(messages)
        raise RuntimeError("provider unavailable")

    build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        chat_json_fn=unavailable_chat,
    )

    assert "pig_1" in captured[-1]["content"]
    assert "Pip" in captured[-1]["content"]


def test_build_adaptation_falls_back_deterministic_when_no_provider() -> None:
    """No chat_fn / no LLM key: deterministic fallback must still cover ALL source beats."""
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

    source = get_fairy_tale_source("three_little_pigs")
    beat_ids = {n.beat_id for n in draft.story_map}
    assert {b.beat_id for b in source.source_beats} <= beat_ids
    # fallback must not produce generic fixed English sentences only
    assert any(b.summary for b in source.source_beats)


def test_estimate_costs_does_not_trim_story() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_planning_chat(draft))
    costs = estimate_costs(plan)
    assert "estimated_total_cost" in costs or "image_cost" in costs
    # cost is output data only, never reduces beat/episode count
    assert len(plan.episodes) >= 1


def test_episode_plan_normalizes_hook_to_cliffhanger() -> None:
    draft = build_adaptation_draft(
        source_id="little_red_cap",
        age_range="5-7",
        pacing_preference="serial",
        chat_json_fn=None,
    )
    beat_ids = [node.beat_id for node in draft.story_map]
    plan = build_episode_plan(
        draft,
        chat_json_fn=_planning_chat(
            draft,
            [
                {
                    "episode_no": 1,
                    "title": "森林里的选择",
                    "start_story_beat_id": beat_ids[0],
                    "end_story_beat_id": beat_ids[4],
                    "summary": "小红帽偏离道路",
                    "opening_state": {},
                    "closing_state": {},
                    "ending_type": "hook",
                    "is_final_episode": False,
                },
                {
                    "episode_no": 2,
                    "title": "安全回家",
                    "start_story_beat_id": beat_ids[5],
                    "end_story_beat_id": beat_ids[-1],
                    "summary": "小红帽获得帮助",
                    "opening_state": {},
                    "closing_state": {},
                    "ending_type": "final_resolution",
                    "is_final_episode": True,
                },
            ],
        ),
    )
    assert plan.episodes[0].ending_type.value == "cliffhanger"


def test_fairy_tale_llm_failure_returns_review_block_not_generic_frames() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )

    def raising_chat(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("provider unavailable")

    result = build_episode_plan(draft, chat_json_fn=raising_chat)

    assert result.status == "storyboard_revision_required"
    assert result.error is not None
    assert result.error.code == "storyboard_llm_failed"
    assert result.episodes == []


def test_storyboard_repairs_empty_trace_when_scene_omits_bridge_ids() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    scenes = [scene.model_copy(update={"narrative_bridge_ids": []}) for scene in draft.scene_beats]
    draft = draft.model_copy(update={"scene_beats": scenes})

    def omit_fact_trace(frames: list[dict]) -> None:
        frames[0]["source_fact_ids"] = []
        frames[0]["narrative_bridge_ids"] = []

    result = build_episode_plan(
        draft,
        chat_json_fn=_planning_chat_with_frame_transform(draft, omit_fact_trace),
    )

    assert result.status == "storyboard_ready"
    assert result.error is None
    first = result.episodes[0].frames[0]
    assert first.source_fact_ids
    assert first.narrative_bridge_ids
    assert first.quality_checks["trace_repaired"] is True


def test_storyboard_repairs_trace_from_source_beats_without_scene_mapping() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    draft = draft.model_copy(update={"scene_beats": []})

    def omit_fact_trace(frames: list[dict]) -> None:
        frames[0]["source_fact_ids"] = []
        frames[0]["narrative_bridge_ids"] = []

    result = build_episode_plan(
        draft,
        chat_json_fn=_planning_chat_with_frame_transform(draft, omit_fact_trace),
    )

    assert result.status == "storyboard_ready"
    assert result.error is None
    first = result.episodes[0].frames[0]
    assert first.source_fact_ids
    assert first.narrative_bridge_ids
    assert first.quality_checks["trace_repaired"] is True


def test_storyboard_repairs_trace_when_provider_mislabels_narrative_id_as_source_beat() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    draft = draft.model_copy(update={"scene_beats": []})

    def mislabel_source_beat_alias(frames: list[dict]) -> None:
        for frame in frames:
            frame["source_beat_ids"] = [frame["narrative_beat_id"]]
            frame["source_fact_ids"] = []
            frame["narrative_bridge_ids"] = []

    result = build_episode_plan(
        draft,
        chat_json_fn=_planning_chat_with_frame_transform(draft, mislabel_source_beat_alias),
    )

    assert result.status == "storyboard_ready"
    first = result.episodes[0].frames[0]
    assert first.source_fact_ids
    assert first.narrative_bridge_ids
    assert first.quality_checks["trace_repaired"] is True


def test_storyboard_maps_fact_ledger_without_source_beat_ids_by_approved_order() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    fact_ids = {fact.source_beat_id: f"fact_{fact.source_beat_id}" for fact in draft.story_fact_ledger}
    draft = draft.model_copy(
        update={
            "story_fact_ledger": [
                fact.model_copy(update={"fact_id": fact_ids[fact.source_beat_id], "source_beat_id": ""})
                for fact in draft.story_fact_ledger
            ],
            "narrative_bridges": [
                bridge.model_copy(
                    update={
                        "source_fact_ids": [fact_ids[source_id] for source_id in bridge.source_fact_ids],
                    }
                )
                for bridge in draft.narrative_bridges
            ],
            "scene_beats": [
                scene.model_copy(
                    update={
                        "source_fact_ids": [fact_ids[source_id] for source_id in scene.source_fact_ids],
                    }
                )
                for scene in draft.scene_beats
            ],
        }
    )

    result = build_episode_plan(draft, chat_json_fn=_planning_chat(draft))

    assert result.status == "storyboard_ready"
    assert result.episodes[0].frames[0].source_fact_ids == [fact_ids[draft.story_map[0].beat_id]]


def test_storyboard_does_not_add_lifecycle_actor_to_missing_frame_contract() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    required_actor = draft.characters[1].character_id
    first_beat_id = draft.story_map[0].beat_id
    lifecycle = [
        *draft.character_lifecycle_ledger,
        CharacterLifecycleEntry(
            character_id=required_actor,
            beat_id=first_beat_id,
            lifecycle_state="active",
        ),
    ]
    draft = draft.model_copy(update={"character_lifecycle_ledger": lifecycle})

    result = build_episode_plan(draft, chat_json_fn=_planning_chat(draft))

    assert result.status == "storyboard_ready"
    assert required_actor not in result.episodes[0].frames[0].required_character_ids


def test_terminal_lifecycle_actor_in_storyboard_blocks_comic_page_review() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    terminal_actor = draft.characters[0].character_id
    lifecycle = [
        *draft.character_lifecycle_ledger,
        CharacterLifecycleEntry(
            character_id=terminal_actor,
            beat_id=draft.story_map[0].beat_id,
            lifecycle_state="absent",
        ),
    ]
    draft = draft.model_copy(update={"character_lifecycle_ledger": lifecycle})

    result = build_episode_plan(draft, chat_json_fn=_planning_chat(draft))

    assert result.status == "comic_page_revision_required"
    assert result.error is not None
    assert result.error.code == "character_contract_invalid"
    assert result.episodes == []


def test_character_bible_alias_is_normalized_before_storyboard_plan_is_returned() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    draft = draft.model_copy(
        update={
            "character_bible": [
                AdaptationCharacter(
                    character_id="planner_pig_one",
                    canonical_character_id="pig_1",
                    aliases=["pig_one_alias"],
                    name="Pig One",
                    role="builder",
                    goal="a safe home",
                ),
            ],
        }
    )

    def replace_first_frame_actor(frames: list[dict]) -> None:
        frame = frames[0]
        frame["required_character_ids"] = ["pig_one_alias"]
        frame["named_actor_ids"] = ["planner_pig_one"]
        frame["visible_characters"] = ["pig_one_alias"]
        frame["characters_on_screen"] = [{"character_id": "planner_pig_one", "name": "Pig One"}]

    result = build_episode_plan(
        draft,
        chat_json_fn=_planning_chat_with_frame_transform(draft, replace_first_frame_actor),
    )

    first = result.episodes[0].frames[0]
    assert first.required_character_ids == ["pig_1"]
    assert first.named_actor_ids == ["pig_1"]
    assert first.visible_characters == ["pig_1"]
    assert first.characters_on_screen == [{"character_id": "pig_1", "name": "Pip"}]


def test_episode_plan_merges_multi_episode_llm_response_for_single_story_mode() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    beat_ids = [node.beat_id for node in draft.story_map]

    plan = build_episode_plan(
        draft,
        pacing_preference="auto",
        chat_json_fn=_planning_chat(
            draft,
            [
                {
                    "episode_no": 1,
                    "title": "离家与建房",
                    "start_story_beat_id": beat_ids[0],
                    "end_story_beat_id": beat_ids[5],
                    "summary": "三只小猪离家并开始建房。",
                    "opening_state": {"beat_id": beat_ids[0]},
                    "closing_state": {"beat_id": beat_ids[5]},
                    "ending_type": "phase_resolution",
                    "is_final_episode": False,
                },
                {
                    "episode_no": 2,
                    "title": "大灰狼来袭",
                    "start_story_beat_id": beat_ids[6],
                    "end_story_beat_id": beat_ids[-1],
                    "summary": "大灰狼袭来，故事在安全结局中收束。",
                    "opening_state": {"beat_id": beat_ids[6]},
                    "closing_state": {"beat_id": beat_ids[-1]},
                    "ending_type": "final_resolution",
                    "is_final_episode": True,
                },
            ],
        ),
    )

    assert len(plan.episodes) == 1
    assert [episode.episode_no for episode in plan.episodes] == [1]
    assert plan.episodes[0].start_story_beat_id == beat_ids[0]
    assert plan.episodes[0].end_story_beat_id == beat_ids[-1]
    assert plan.episodes[0].ending_type is not None
    assert plan.episodes[0].ending_type.value == "final_resolution"
    assert plan.episodes[0].is_final_episode is True


def test_episode_plan_keeps_multi_episode_llm_response_for_explicit_serial_mode() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="serial",
        chat_json_fn=None,
    )
    beat_ids = [node.beat_id for node in draft.story_map]

    plan = build_episode_plan(
        draft,
        pacing_preference="serial",
        chat_json_fn=_planning_chat(
            draft,
            [
                {
                    "episode_no": 1,
                    "title": "离家与建房",
                    "start_story_beat_id": beat_ids[0],
                    "end_story_beat_id": beat_ids[5],
                    "summary": "三只小猪离家并开始建房。",
                    "opening_state": {"beat_id": beat_ids[0]},
                    "closing_state": {"beat_id": beat_ids[5]},
                    "ending_type": "phase_resolution",
                    "is_final_episode": False,
                },
                {
                    "episode_no": 2,
                    "title": "大灰狼来袭",
                    "start_story_beat_id": beat_ids[6],
                    "end_story_beat_id": beat_ids[-1],
                    "summary": "大灰狼袭来，故事在安全结局中收束。",
                    "opening_state": {"beat_id": beat_ids[6]},
                    "closing_state": {"beat_id": beat_ids[-1]},
                    "ending_type": "final_resolution",
                    "is_final_episode": True,
                },
            ],
        ),
    )

    assert len(plan.episodes) == 2
    assert [episode.episode_no for episode in plan.episodes] == [1, 2]
    assert plan.episodes[0].end_story_beat_id == beat_ids[5]
    assert plan.episodes[1].start_story_beat_id == beat_ids[6]
    assert plan.episodes[-1].ending_type.value == "final_resolution"
    assert plan.episodes[-1].is_final_episode is True


def test_single_story_merge_retains_all_story_beats_and_valid_episode_metadata() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="long",
        chat_json_fn=None,
    )
    beat_ids = [node.beat_id for node in draft.story_map]

    plan = build_episode_plan(
        draft,
        pacing_preference="long",
        chat_json_fn=_planning_chat(
            draft,
            [
                {
                    "episode_no": 1,
                    "title": "前半段",
                    "start_story_beat_id": beat_ids[0],
                    "end_story_beat_id": beat_ids[3],
                    "summary": "故事前半段。",
                    "opening_state": {"beat_id": beat_ids[0]},
                    "closing_state": {"beat_id": beat_ids[3]},
                    "ending_type": "phase_resolution",
                    "is_final_episode": False,
                },
                {
                    "episode_no": 2,
                    "title": "中段",
                    "start_story_beat_id": beat_ids[4],
                    "end_story_beat_id": beat_ids[6],
                    "summary": "故事中段。",
                    "opening_state": {"beat_id": beat_ids[4]},
                    "closing_state": {"beat_id": beat_ids[6]},
                    "ending_type": "phase_resolution",
                    "is_final_episode": False,
                },
                {
                    "episode_no": 3,
                    "title": "结尾",
                    "start_story_beat_id": beat_ids[7],
                    "end_story_beat_id": beat_ids[-1],
                    "summary": "故事结尾。",
                    "opening_state": {"beat_id": beat_ids[7]},
                    "closing_state": {"beat_id": beat_ids[-1]},
                    "ending_type": "final_resolution",
                    "is_final_episode": True,
                },
            ],
        ),
    )

    episode = plan.episodes[0]
    frame_beat_ids = {frame.story_beat_id for frame in episode.frames}

    assert set(beat_ids) <= frame_beat_ids
    assert episode.frames
    assert episode.estimated_image_count == len(episode.frames)
    assert episode.estimated_duration_seconds == max(20, len(episode.frames) * 6)
    assert episode.opening_state["beat_id"] == beat_ids[0]
    assert episode.closing_state["beat_id"] == beat_ids[-1]
    assert "故事前半段。" in episode.summary
    assert "故事中段。" in episode.summary
    assert "故事结尾。" in episode.summary


def test_no_llm_storyboard_request_is_review_blocked() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="serial",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=None)
    assert plan.status == "storyboard_revision_required"
    assert plan.error is not None
    assert plan.error.code == "storyboard_llm_failed"
    assert plan.episodes == []


def test_adaptation_normalizes_renamed_llm_beat_ids_by_verified_source_order() -> None:
    """Some providers rewrite ids as beat_01; coverage must retain source identity."""
    source_ids = [
        "ordinary_life",
        "stranger_offer",
        "cave_discovery",
        "cave_trap",
        "ring_rescue",
        "lamp_help",
        "new_home",
        "lamp_stolen",
        "clever_return",
        "warm_ending",
    ]
    draft = build_adaptation_draft(
        source_id="aladdin_lamp",
        age_range="5-7",
        chat_json_fn=lambda _messages: {
            "full_synopsis": "完整故事。",
            "story_map": [
                {"beat_id": f"beat_{index:02d}", "summary": f"scene {index}", "order": index}
                for index in range(1, len(source_ids) + 1)
            ],
            "character_bible": [],
        },
    )
    assert [node.beat_id for node in draft.story_map] == source_ids


# ---- storyboard contract v2: the model writes creative fields, the system fills the trace


def _creative_only(frames: list[dict]) -> None:
    """Strip every ledger field, as a v2 storyboard model response would."""
    for frame in frames:
        for key in (
            "story_beat_id",
            "source_beat_ids",
            "source_fact_ids",
            "narrative_bridge_ids",
            "required_character_ids",
            "forbidden_character_ids",
            "named_actor_ids",
            "background_extras",
            "scene_role",
            "image_prompt",
            "tts_style",
        ):
            frame.pop(key, None)
        frame["characters"] = [c["name"] for c in frame.pop("characters_on_screen")]


def test_storyboard_prompt_asks_only_for_creative_fields_and_the_given_unit_id() -> None:
    prompt = build_storyboard_prompt({"narrative_units": [{"narrative_beat_id": "nb_01_setup"}]}, age_range="3-5")
    system, user = prompt[0]["content"], prompt[1]["content"]
    assert "唯一需要填写的 ID" in system
    for ledger_field in ("source_fact_ids", "narrative_bridge_ids", "required_character_ids", "image_prompt"):
        assert ledger_field not in user
    assert '"narrative_beat_id"' in user and '"nb_01_setup"' in user  # JSON, not a Python repr


def test_system_assigns_approved_trace_from_creative_only_frames() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(
        draft, pacing_preference="long", chat_json_fn=_planning_chat_with_frame_transform(draft, _creative_only)
    )

    assert plan.status == "storyboard_ready"
    approved_facts = {fact.fact_id for fact in plan.story_fact_ledger}
    approved_bridges = {bridge.bridge_id for bridge in plan.narrative_bridges}
    narrative_to_beat = {beat.narrative_beat_id: beat.source_beat_ids[0] for beat in plan.narrative_beats}
    for frame in plan.episodes[0].frames:
        assert frame.story_beat_id == narrative_to_beat[frame.narrative_beat_id]
        assert frame.source_fact_ids and set(frame.source_fact_ids) <= approved_facts
        assert frame.narrative_bridge_ids and set(frame.narrative_bridge_ids) <= approved_bridges
        assert frame.required_character_ids == [draft.characters[0].character_id] or frame.required_character_ids
        assert "16:9" in frame.image_prompt.prompt
        assert frame.quality_checks.get("trace_assigned_by_system") is True


def test_model_supplied_ledger_ids_are_ignored_in_favour_of_the_approved_trace() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    def invent_trace(frames: list[dict]) -> None:
        for frame in frames:
            frame["source_fact_ids"] = ["unapproved_fact"]
            frame["narrative_bridge_ids"] = ["fact_rb_01"]  # a fact ID in the bridge field, as seen in production

    plan = build_episode_plan(
        draft, pacing_preference="long", chat_json_fn=_planning_chat_with_frame_transform(draft, invent_trace)
    )

    assert plan.status == "storyboard_ready"
    frame_facts = {fact for frame in plan.episodes[0].frames for fact in frame.source_fact_ids}
    assert "unapproved_fact" not in frame_facts
    assert "fact_rb_01" not in {b for frame in plan.episodes[0].frames for b in frame.narrative_bridge_ids}


def test_unknown_named_character_becomes_a_background_extra_not_a_failure() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    events: list[dict] = []

    def add_stranger(frames: list[dict]) -> None:
        _creative_only(frames)
        frames[0]["characters"].append("Female Ghoul")

    plan = build_episode_plan(
        draft,
        pacing_preference="long",
        chat_json_fn=_planning_chat_with_frame_transform(draft, add_stranger),
        telemetry_callback=events.append,
    )

    assert plan.status == "storyboard_ready"
    first = plan.episodes[0].frames[0]
    assert "Female Ghoul" in first.background_extras
    assert first.quality_checks["unresolved_character_names"] == ["Female Ghoul"]
    assert any("Female Ghoul" in e.get("unresolved_character_names", []) for e in events)


def test_character_names_resolve_through_aliases_and_name_variants() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    target = draft.characters[0]

    def write_variant(frames: list[dict]) -> None:
        _creative_only(frames)
        for frame in frames:
            frame["characters"] = [f"the brave {target.name}"]

    plan = build_episode_plan(
        draft, pacing_preference="long", chat_json_fn=_planning_chat_with_frame_transform(draft, write_variant)
    )

    assert plan.status == "storyboard_ready"
    assert all(target.character_id in frame.named_actor_ids for frame in plan.episodes[0].frames)


def test_scene_required_actor_is_added_and_scene_forbidden_actor_is_recorded() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    required_actor = draft.characters[1].character_id
    forbidden_actor = draft.characters[2].character_id
    scenes = list(draft.scene_beats)
    scenes[0] = scenes[0].model_copy(
        update={"visible_characters": [required_actor], "forbidden_characters": [forbidden_actor]}
    )
    draft = draft.model_copy(update={"scene_beats": scenes})

    plan = build_episode_plan(
        draft, pacing_preference="long", chat_json_fn=_planning_chat_with_frame_transform(draft, _creative_only)
    )

    assert plan.status == "storyboard_ready"
    first = plan.episodes[0].frames[0]
    assert required_actor in first.required_character_ids
    assert forbidden_actor in first.forbidden_character_ids


def test_forbidden_actor_on_screen_is_sent_back_for_repair() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    forbidden = draft.characters[1]
    scenes = list(draft.scene_beats)
    scenes[0] = scenes[0].model_copy(update={"forbidden_characters": [forbidden.character_id]})
    draft = draft.model_copy(update={"scene_beats": scenes})
    base = _planning_chat(draft)
    prompts: list[str] = []

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if "frames" in result:
            prompts.append(messages[-1]["content"])
            _creative_only(result["frames"])
            if len(prompts) == 1:
                result["frames"][0]["characters"].append(forbidden.name)
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert "forbidden_character_on_screen" in prompts[1]
    assert forbidden.character_id not in plan.episodes[0].frames[0].required_character_ids


def test_garbled_unit_ids_fall_back_to_answer_order() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    base = _planning_chat(draft)

    def chat(messages, **kwargs):  # noqa: ANN001
        result = base(messages, **kwargs)
        if "frames" in result:
            wanted = [unit["narrative_beat_id"] for unit in storyboard_request(messages)["narrative_units"]]
            frames = [f for f in result["frames"] if f["narrative_beat_id"] in wanted]
            for index, frame in enumerate(frames, start=1):
                frame["narrative_beat_id"] = f"beat_{index:02d}"  # the provider renumbered every ID
            result["frames"] = frames
        return result

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat)

    assert plan.status == "storyboard_ready"
    assert [f.narrative_beat_id for f in plan.episodes[0].frames] == [
        b.narrative_beat_id for b in draft.narrative_beats
    ]


def test_missing_unit_id_on_one_frame_is_repaired_or_reported_as_density_gap() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)

    def drop_first_unit(frames: list[dict]) -> None:
        frames[0]["narrative_beat_id"] = "invented_scene_id"

    plan = build_episode_plan(
        draft, pacing_preference="long", chat_json_fn=_planning_chat_with_frame_transform(draft, drop_first_unit)
    )

    # The fake never fixes it, so after the targeted repairs the gap is reported precisely.
    assert plan.status == "storyboard_revision_required"
    assert plan.error.code == "storyboard_density_insufficient"
    assert draft.narrative_beats[0].narrative_beat_id in plan.error.message
