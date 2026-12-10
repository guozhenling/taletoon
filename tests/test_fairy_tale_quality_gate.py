from __future__ import annotations

import json
from pathlib import Path

from taletoon.db.models import StoryLibraryReview
from taletoon.picturebook import fairy_tale_quality
from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import StoryAdaptationDraft, StoryMapNode
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
from taletoon.picturebook.fairy_tale_service import (
    _storyboard_beat_batches,
    build_adaptation_draft,
    build_episode_plan,
)
from taletoon.story_library.repositories import get_story
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.source_resolver import resolve_story_library_source


def load_quality_fixture(story_id: str) -> dict:
    path = Path(__file__).parent / "fixtures" / "fairy_tales" / f"{story_id}_quality_contract.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_storyboard_batches_keep_contiguous_source_beats_with_a_two_beat_limit() -> None:
    beats = [StoryMapNode(beat_id=f"beat_{index}", summary=str(index), order=index) for index in range(1, 10)]

    batches = _storyboard_beat_batches(beats)

    assert [[beat.beat_id for beat in batch] for batch in batches] == [
        ["beat_1", "beat_2"],
        ["beat_3", "beat_4"],
        ["beat_5", "beat_6"],
        ["beat_7", "beat_8"],
        ["beat_9"],
    ]
    assert all(len(batch) <= 2 for batch in batches)


def test_storyboard_batches_emit_redacted_performance_telemetry() -> None:
    source = get_fairy_tale_source("three_little_pigs")
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        chat_json_fn=None,
        source_override=source,
    )
    telemetry: list[dict] = []

    plan = build_episode_plan(
        draft,
        pacing_preference="long",
        chat_json_fn=_quality_planning_chat(draft),
        telemetry_callback=telemetry.append,
    )

    expected_batch_sizes = [len(batch) for batch in _storyboard_beat_batches(list(draft.story_map))]
    storyboard_telemetry = [item for item in telemetry if item["request_kind"] == "storyboard_batch"]
    assert len(telemetry) == len(expected_batch_sizes) + 1
    assert telemetry[0]["request_kind"] == "episode_plan"
    assert [item["source_beat_count"] for item in storyboard_telemetry] == expected_batch_sizes
    assert all(item["request_kind"] == "storyboard_batch" for item in storyboard_telemetry)
    assert all(item["outcome"] == "succeeded" for item in telemetry)
    assert all(item["input_token_estimate"] > 0 for item in telemetry)
    assert all(item["output_token_estimate"] > 0 for item in telemetry)
    assert all(item["elapsed_ms"] >= 0 for item in telemetry)
    assert all("messages" not in item and "response" not in item for item in telemetry)
    assert len(plan.episodes[0].frames) == len(draft.narrative_beats)


def _quality_planning_chat(draft):  # noqa: ANN001
    beat_ids = [beat.beat_id for beat in draft.story_map]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {
                "episodes": [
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
            }
        character = draft.characters[0]
        forbidden = [item.character_id for item in draft.characters[1:]]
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
                for index, scene in enumerate(draft.narrative_beats, start=1)
            ]
        }

    return chat


def test_enchanted_horse_quality_fixture_matches_approved_story_library(db_session) -> None:
    seed_public_domain_catalog(db_session)
    fixture = load_quality_fixture("enchanted_horse")
    item = get_story(db_session, "enchanted_horse")
    assert item is not None
    review = (
        db_session.query(StoryLibraryReview)
        .filter_by(version_id=item.current_version_id)
        .order_by(StoryLibraryReview.id.desc())
        .first()
    )
    assert review is not None
    review.source_beats_json = [
        {"beat_id": beat_id, "summary": beat_id, "required": True, "order": index}
        for index, beat_id in enumerate(fixture["required_source_beat_ids"], start=1)
    ]
    review.character_bible_json = fixture["characters"]
    review.fidelity_result_json = {"production_eligible": True, "blockers": [], "advisories": []}
    item.status = "approved"
    item.is_active = True
    item.approved_version_id = item.current_version_id
    db_session.flush()
    source = resolve_story_library_source(db_session, "enchanted_horse")

    assert source is not None
    assert fixture["source_id"] == source.source_id
    assert fixture["required_source_beat_ids"] == [beat.beat_id for beat in source.source_beats if beat.required]
    assert len(fixture["required_source_beat_ids"]) == 16


def test_enchanted_horse_stub_planning_keeps_all_source_beats_and_builds_storyboards(db_session) -> None:
    seed_public_domain_catalog(db_session)
    fixture = load_quality_fixture("enchanted_horse")
    item = get_story(db_session, "enchanted_horse")
    assert item is not None
    review = (
        db_session.query(StoryLibraryReview)
        .filter_by(version_id=item.current_version_id)
        .order_by(StoryLibraryReview.id.desc())
        .first()
    )
    assert review is not None
    review.source_beats_json = [
        {"beat_id": beat_id, "summary": beat_id, "required": True, "order": index}
        for index, beat_id in enumerate(fixture["required_source_beat_ids"], start=1)
    ]
    review.character_bible_json = fixture["characters"]
    review.fidelity_result_json = {"production_eligible": True, "blockers": [], "advisories": []}
    item.status = "approved"
    item.is_active = True
    item.approved_version_id = item.current_version_id
    db_session.flush()
    source = resolve_story_library_source(db_session, "enchanted_horse")
    assert source is not None

    draft = build_adaptation_draft(
        source_id="enchanted_horse", age_range="3-5", chat_json_fn=None, source_override=source
    )
    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=_quality_planning_chat(draft))
    result = evaluate_adaptation_quality(plan)

    assert result["blocked"] is False
    assert len(plan.story_fact_ledger) == 16
    assert len(plan.episodes[0].frames) == len(draft.narrative_beats)


def _adaptation_missing_node() -> StoryAdaptationDraft:
    """An adaptation that omits a required source beat is blocked."""
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    # remove one required beat from story_map to simulate a missing node
    draft = draft.model_copy(update={"story_map": [n for n in draft.story_map if n.beat_id != "brick_choice"]})
    return draft


def test_quality_blocks_missing_source_node() -> None:
    result = evaluate_adaptation_quality(_adaptation_missing_node())
    assert result["blocked"] is True
    assert any(
        "missing" in issue.get("code", "").lower() or "coverage" in issue.get("code", "").lower()
        for issue in result["issues"]
    )


def test_quality_blocks_when_final_episode_lacks_final_resolution() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    # tamper: final episode not final_resolution
    eps = list(plan.episodes)
    eps[-1] = eps[-1].model_copy(update={"is_final_episode": False, "ending_type": "phase_resolution"})
    # Re-run with a draft that has no final_resolution episode at all -> model validator catches it,
    # but quality gate must also flag final-resolution absence for already-built plans.
    result = evaluate_adaptation_quality(plan.model_copy(update={"episodes": eps}))
    # The plan now violates "exactly one final episode"; quality gate flags it.
    assert result["blocked"] is True


def test_quality_passes_for_clean_complete_adaptation() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    result = evaluate_adaptation_quality(plan)
    assert result["blocked"] is False
    assert result["issues"] == []


def test_quality_blocks_duplicate_storyboard_progression() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs",
        age_range="3-5",
        pacing_preference="auto",
        chat_json_fn=None,
    )
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    first_episode = plan.episodes[0]
    first, second = first_episode.frames[:2]
    duplicate = second.model_copy(
        update={
            "narration": f"Then, {first.narration}",
            "subtitle_text": f"Then, {first.subtitle_text}",
            "visual_action": f"Then, {first.visual_action}",
        }
    )
    episode = first_episode.model_copy(update={"frames": [first, duplicate, *first_episode.frames[2:]]})

    result = evaluate_adaptation_quality(plan.model_copy(update={"episodes": [episode]}))

    assert result["blocked"] is True
    codes = {issue["code"] for issue in result["issues"]}
    assert "quality.duplicate_storyboard_narration" in codes
    assert "quality.duplicate_storyboard_action" in codes


def test_scene_actor_missing_from_required_ids_blocks_plan() -> None:
    frame = {
        "frame_no": 1,
        "story_beat_id": "marriage_offer",
        "visual_action": "The fairy wife asks to join.",
        "required_character_ids": ["char_old_man"],
        "forbidden_character_ids": ["char_eldest_brother", "char_second_brother"],
        "named_actor_ids": ["char_fairy_wife"],
        "background_extras": "none",
        "scene_role": "marriage_offer",
    }

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids={
            "char_old_man": "char_old_man",
            "char_fairy_wife": "char_fairy_wife",
            "char_eldest_brother": "char_eldest_brother",
            "char_second_brother": "char_second_brother",
        },
    )

    assert result.issues[0].code == "named_character_not_whitelisted"


def test_active_lifecycle_actor_does_not_repair_missing_required_ids() -> None:
    frame = {
        "frame_no": 1,
        "story_beat_id": "opening",
        "narrative_beat_id": "opening",
        "required_character_ids": ["hero"],
        "forbidden_character_ids": [],
        "named_actor_ids": ["hero"],
        "characters_on_screen": [{"character_id": "hero"}],
        "visible_characters": ["hero"],
        "background_extras": "none",
        "scene_role": "story_action",
    }

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids={"hero": "hero", "witness": "witness"},
        character_lifecycle_ledger=[
            {
                "character_id": "witness",
                "beat_id": "opening",
                "lifecycle_state": "active",
            }
        ],
        repair_missing_required_scene_actors=True,
    )

    assert result.blocked is False
    assert result.normalized_frames[0]["required_character_ids"] == ["hero"]


def test_active_lifecycle_character_is_not_added_to_every_frame() -> None:
    frames = [
        {
            "frame_no": 1,
            "story_beat_id": "b5",
            "narrative_beat_id": "b5",
            "required_character_ids": ["hero"],
            "forbidden_character_ids": [],
            "named_actor_ids": ["hero"],
            "characters_on_screen": [{"character_id": "hero"}],
            "visible_characters": ["hero"],
            "background_extras": "none",
            "scene_role": "setup",
        },
        {
            "frame_no": 2,
            "story_beat_id": "b5",
            "narrative_beat_id": "b5",
            "required_character_ids": ["hero", "mother"],
            "forbidden_character_ids": [],
            "named_actor_ids": ["hero", "mother"],
            "characters_on_screen": [{"character_id": "hero"}, {"character_id": "mother"}],
            "visible_characters": ["hero", "mother"],
            "background_extras": "none",
            "scene_role": "arrival",
        },
    ]

    result = fairy_tale_quality.validate_storyboard_character_contract(
        frames,
        canonical_character_ids={"hero": "hero", "mother": "mother"},
        character_lifecycle_ledger=[
            {
                "character_id": "mother",
                "beat_id": "b5",
                "lifecycle_state": "active",
            }
        ],
    )

    assert result.blocked is False
    assert [frame["required_character_ids"] for frame in result.normalized_frames] == [
        ["hero"],
        ["hero", "mother"],
    ]


def test_quality_repair_does_not_reintroduce_approved_forbidden_actor() -> None:
    frame = {
        "frame_no": 1,
        "story_beat_id": "opening",
        "narrative_beat_id": "opening",
        "required_character_ids": ["mother", "hero"],
        "forbidden_character_ids": [],
        "named_actor_ids": ["hero"],
        "characters_on_screen": [{"character_id": "mother"}, {"character_id": "hero"}],
        "visible_characters": ["hero"],
        "background_extras": "none",
        "scene_role": "story_action",
        "quality_checks": {"character_contract_fields_repaired": ["required_character_ids", "forbidden_character_ids"]},
    }

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids={"hero": "hero", "mother": "mother"},
        approved_scene_beats=[
            {"beat_id": "opening", "visible_characters": ["hero"], "forbidden_characters": ["mother"]}
        ],
        repair_missing_required_scene_actors=True,
    )

    assert result.blocked is False
    assert result.normalized_frames[0]["required_character_ids"] == ["hero"]


def test_structured_on_screen_actor_missing_from_required_ids_blocks_plan() -> None:
    frame = {
        "frame_no": 1,
        "required_character_ids": ["char_old_man"],
        "forbidden_character_ids": [],
        "named_actor_ids": [],
        "characters_on_screen": [{"character_id": "char_fairy_wife"}],
        "visible_characters": ["char_fairy_wife"],
        "background_extras": "none",
        "scene_role": "marriage_offer",
    }

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids={
            "char_old_man": "char_old_man",
            "char_fairy_wife": "char_fairy_wife",
        },
    )

    assert any(issue.code == "named_character_not_whitelisted" for issue in result.issues)


def test_character_contract_diagnostics_sort_unknown_actor_ids() -> None:
    frame = {
        "frame_no": 1,
        "required_character_ids": ["z_unknown", "a_unknown"],
        "forbidden_character_ids": [],
        "named_actor_ids": [],
        "characters_on_screen": [],
        "visible_characters": [],
        "background_extras": "none",
        "scene_role": "story_action",
    }

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids={"char_old_man": "char_old_man"},
    )

    assert [issue.details["alias"] for issue in result.issues] == ["a_unknown", "z_unknown"]


def test_quality_normalizes_approved_scene_aliases() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    alias = "scene_pig_one"
    scenes = list(plan.scene_beats)
    scenes[0] = scenes[0].model_copy(update={"character_aliases": {alias: "pig_1"}})
    first = (
        plan.episodes[0]
        .frames[0]
        .model_copy(
            update={
                "required_character_ids": [alias],
                "named_actor_ids": [alias],
                "visible_characters": [alias],
                "characters_on_screen": [{"character_id": alias, "name": "Pip"}],
            }
        )
    )
    episode = plan.episodes[0].model_copy(update={"frames": [first, *plan.episodes[0].frames[1:]]})

    result = evaluate_adaptation_quality(
        plan.model_copy(
            update={
                "scene_beats": scenes,
                "episodes": [episode],
            }
        )
    )

    assert result["blocked"] is False
    assert result["issues"] == []


def test_quality_accepts_source_scene_ledger_for_narrative_storyboards() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    source_scenes = [scene.model_copy(update={"beat_id": scene.source_fact_ids[0]}) for scene in plan.scene_beats]

    result = evaluate_adaptation_quality(plan.model_copy(update={"scene_beats": source_scenes}))

    assert result["blocked"] is False
    assert result["issues"] == []


def test_quality_normalizes_slugified_approved_character_name() -> None:
    frame = {
        "frame_no": 1,
        "required_character_ids": ["harun_al_rashid"],
        "forbidden_character_ids": [],
        "named_actor_ids": ["harun_al_rashid"],
        "characters_on_screen": [{"character_id": "harun_al_rashid", "name": "Harun al-Rashid"}],
        "visible_characters": ["harun_al_rashid"],
        "background_extras": "none",
        "scene_role": "story_action",
    }

    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[
            {
                "character_id": "caliph",
                "name": "Harun al-Rashid",
                "aliases": [],
            }
        ],
        character_bible=[],
        scene_beats=[],
    )
    result = fairy_tale_quality.validate_storyboard_character_contract(
        [frame],
        canonical_character_ids=approved,
    )

    assert result.blocked is False
    assert result.normalized_frames[0]["required_character_ids"] == ["caliph"]


def test_quality_normalizes_legacy_caliph_character_id_variant() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[
            {
                "character_id": "caliph_haroun_al_raschid",
                "name": "哈伦·拉希德",
            }
        ],
        character_bible=[],
        scene_beats=[],
    )

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [
            {
                "frame_no": 1,
                "required_character_ids": ["harun_al_rashid"],
                "forbidden_character_ids": [],
                "named_actor_ids": [],
                "characters_on_screen": [],
                "visible_characters": [],
                "background_extras": "none",
                "scene_role": "story_action",
            }
        ],
        canonical_character_ids=approved,
    )

    assert result.blocked is False
    assert result.normalized_frames[0]["required_character_ids"] == ["caliph_haroun_al_raschid"]


def test_quality_resolves_adaptation_alias_to_unique_source_character() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[
            {
                "character_id": "caliph_haroun_al_raschid",
                "name": "哈伦·拉希德",
            }
        ],
        character_bible=[
            {
                "character_id": "harun_al_rashid",
                "name": "Harun al-Rashid",
                "canonical_character_id": "",
            }
        ],
        scene_beats=[],
    )

    assert approved["harun_al_rashid"] == "caliph_haroun_al_raschid"


def test_quality_keeps_source_id_as_authority_for_little_red_cap_alias() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[{"character_id": "red_cap", "name": "Little Red-Cap"}],
        character_bible=[{"character_id": "little_red_cap", "name": "Little Red-Cap"}],
        scene_beats=[],
    )

    assert approved["little_red_cap"] == "red_cap"
    assert set(approved.values()) == {"red_cap"}


def test_quality_accepts_legacy_char_prefixed_source_id_alias() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[{"character_id": "char_emperor", "name": "皇帝"}],
        character_bible=[{"character_id": "emperor", "name": "Emperor"}],
        scene_beats=[],
    )

    assert approved["emperor"] == "char_emperor"
    assert set(approved.values()) == {"char_emperor"}


def test_quality_allows_source_approved_transient_mother_but_rejects_unknown_actor() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[
            {"character_id": "red_cap", "name": "Little Red-Cap"},
            {"character_id": "mother", "name": "Mother", "is_recurring": False},
        ],
        character_bible=[{"character_id": "mother", "name": "Mother"}],
        scene_beats=[],
    )

    assert approved["mother"] == "mother"
    assert "unrelated_actor" not in approved


def test_quality_rejects_adaptation_only_character_id() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[{"character_id": "red_cap", "name": "Little Red-Cap"}],
        character_bible=[{"character_id": "crowd_child", "name": "A crowd child"}],
        scene_beats=[],
    )

    assert "crowd_child" not in approved


def test_quality_keeps_ambiguous_normalized_character_alias_invalid() -> None:
    approved = fairy_tale_quality.approved_canonical_character_ids(
        characters=[
            {"character_id": "caliph", "name": "Harun al-Rashid"},
            {"character_id": "historian", "name": "Harun al Rashid"},
        ],
        character_bible=[],
        scene_beats=[],
    )

    result = fairy_tale_quality.validate_storyboard_character_contract(
        [
            {
                "frame_no": 1,
                "required_character_ids": ["harun_al_rashid"],
                "forbidden_character_ids": [],
                "named_actor_ids": [],
                "characters_on_screen": [],
                "visible_characters": [],
                "background_extras": "none",
                "scene_role": "story_action",
            }
        ],
        canonical_character_ids=approved,
    )

    assert result.blocked is True
    assert any("harun_al_rashid" in issue.message for issue in result.issues)


def test_quality_uses_source_beat_ids_for_fact_ledger_coverage() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    fact_id_map = {fact.fact_id: f"fact_{index:03d}" for index, fact in enumerate(plan.story_fact_ledger, start=1)}
    facts = [fact.model_copy(update={"fact_id": fact_id_map[fact.fact_id]}) for fact in plan.story_fact_ledger]
    bridges = [
        bridge.model_copy(update={"source_fact_ids": [fact_id_map[item] for item in bridge.source_fact_ids]})
        for bridge in plan.narrative_bridges
    ]
    scenes = [
        scene.model_copy(update={"source_fact_ids": [fact_id_map[item] for item in scene.source_fact_ids]})
        for scene in plan.scene_beats
    ]
    episodes = [
        episode.model_copy(
            update={
                "frames": [
                    frame.model_copy(update={"source_fact_ids": [fact_id_map[item] for item in frame.source_fact_ids]})
                    for frame in episode.frames
                ],
            }
        )
        for episode in plan.episodes
    ]
    review = plan.independent_review.model_copy(
        update={
            "reviewed_fact_ids": [fact_id_map[item] for item in plan.independent_review.reviewed_fact_ids],
        }
    )

    result = evaluate_adaptation_quality(
        plan.model_copy(
            update={
                "story_fact_ledger": facts,
                "narrative_bridges": bridges,
                "scene_beats": scenes,
                "episodes": episodes,
                "independent_review": review,
            }
        )
    )

    assert result["blocked"] is False
    assert result["issues"] == []


def test_quality_locates_issues_to_episode_or_frame() -> None:
    result = evaluate_adaptation_quality(_adaptation_missing_node())
    locatable = [
        i for i in result["issues"] if i["code"].startswith(("coverage.", "frame.", "episodes.split", "episodes.final"))
    ]
    assert locatable, "expected at least one issue locatable to episode/frame/beat"
    for issue in locatable:
        assert "beat_id" in issue or "episode_no" in issue or "frame_no" in issue


def test_quality_blocks_frame_with_missing_causal_chain() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    frame = plan.episodes[0].frames[0].model_copy(update={"causal_link": {}, "previous_state": {}, "next_state": {}})
    episode = plan.episodes[0].model_copy(update={"frames": [frame, *plan.episodes[0].frames[1:]]})
    result = evaluate_adaptation_quality(plan.model_copy(update={"episodes": [episode]}))

    assert result["blocked"] is True
    assert any(issue["code"] == "frame.missing_causal_chain" for issue in result["issues"])


def test_quality_accepts_explained_state_causal_chain_from_persisted_storyboard() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="auto", chat_json_fn=_quality_planning_chat(draft))
    frame = (
        plan.episodes[0]
        .frames[0]
        .model_copy(
            update={
                "causal_link": {"fact_id": "fact_01", "explanation": "The choice changes the next scene."},
                "previous_state": {"location": "home"},
                "next_state": {"location": "road"},
            }
        )
    )
    episode = plan.episodes[0].model_copy(update={"frames": [frame, *plan.episodes[0].frames[1:]]})

    result = evaluate_adaptation_quality(plan.model_copy(update={"episodes": [episode]}))

    assert result["blocked"] is False


def test_quality_blocks_reappearance_of_character_after_terminal_lifecycle_state() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=_quality_planning_chat(draft))
    frame = (
        plan.episodes[0]
        .frames[-1]
        .model_copy(
            update={
                "characters_on_screen": [{"character_id": "wolf", "name": "Wolf"}],
            }
        )
    )
    episode = plan.episodes[0].model_copy(update={"frames": [*plan.episodes[0].frames[:-1], frame]})
    lifecycle = [
        {
            "character_id": "wolf",
            "beat_id": "straw_house_falls",
            "lifecycle_state": "absent",
            "allowed_next_appearances": [],
        }
    ]
    result = evaluate_adaptation_quality(
        plan.model_copy(update={"episodes": [episode], "character_lifecycle_ledger": lifecycle})
    )

    assert result["blocked"] is True
    assert any(issue["code"] == "character.lifecycle_reappearance" for issue in result["issues"])
