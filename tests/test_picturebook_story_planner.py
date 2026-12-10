from __future__ import annotations

from taletoon.picturebook.continuity import validate_continuity
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.quality import validate_script_quality
from taletoon.picturebook.schemas import PicturebookPlanRequest
from taletoon.picturebook.story_planner import build_story_plan


def _source_reference() -> dict:
    return {
        "source_reports": [
            {"run_id": "run-a", "title": "Garden story", "status": "success"},
            {"run_id": "run-b", "title": "Scarf character", "status": "success"},
        ],
        "primary_style": {
            "style_summary": "warm watercolor storybook",
            "visual_style": {"palette": "apple red and garden green"},
        },
        "story_patterns": {
            "core_template": "问题开场 -> 行动 -> 转折 -> 解决 -> 收尾",
            "narrative_beats": ["问题开场", "行动", "转折", "解决", "收尾"],
        },
        "audio_pattern": {"delivery_style": "gentle narration", "tempo": "medium"},
        "generation_constraints": {
            "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
        },
    }


def test_story_plan_defaults_to_continuous_eight_page_story_with_required_page_data() -> None:
    request = PicturebookPlanRequest(
        target_word="apple",
        target_word_cn="苹果",
        generation_mode="story_narrative_v1",
        topic_name="Little Bear Finds an Apple",
        topic_brief="A small bear learns to ask friends for help in the garden.",
        primary_learning_word="brave",
        target_vocabulary=["bear", "apple", "friend"],
        target_duration_seconds=60,
    )

    plan = build_story_plan(request, _source_reference())

    assert 7 <= len(plan.pages) <= 10
    assert [page.data["scene_role"] for page in plan.pages] == [
        "title",
        "scene",
        "problem",
        "first_action",
        "change",
        "resolution_action",
        "result",
        "review",
    ]
    assert plan.pages[0].english_sentence == "Little Bear is brave."
    assert plan.pages[0].chinese_gloss == "小熊很勇敢。"
    assert plan.pages[-1].data["story_beat"] == "review brave, bear, apple, and friend"
    assert plan.pages[-1].learning_goal == "复习/跟读"
    assert all(page.english_sentence and page.chinese_gloss for page in plan.pages)
    assert all(page.action_prompt for page in plan.pages)
    assert all(page.data["emotion"] for page in plan.pages)
    assert not [issue for issue in validate_continuity(plan) if issue["severity"] == "error"]

    required_data_keys = {
        "scene_role",
        "story_beat",
        "learning_targets",
        "previous_state",
        "next_state",
        "continuity_constraints",
        "reference_report_ids",
    }
    for page in plan.pages:
        assert required_data_keys <= set(page.data)
        assert page.data["reference_report_ids"] == ["run-a", "run-b"]
        assert "same little bear with a red scarf" in page.data["continuity_constraints"]
        assert "brave" in page.data["learning_targets"]


def test_story_plan_respects_page_count_and_dispatches_from_picturebook_planner() -> None:
    request = PicturebookPlanRequest(
        target_word="apple",
        target_word_cn="苹果",
        generation_mode="story_narrative_v1",
        topic_name="Little Bear Finds an Apple",
        primary_learning_word="brave",
        target_vocabulary=["apple"],
        page_count=7,
        target_duration_seconds=35,
    )

    direct_plan = build_story_plan(request, _source_reference())
    dispatched_plan = build_picturebook_plan(request, source_asset=_source_reference())

    assert len(direct_plan.pages) == 7
    assert direct_plan.pages[0].time_range == "0:00-0:05"
    assert direct_plan.pages[-1].time_range == "0:30-0:35"
    assert [page.data["scene_role"] for page in dispatched_plan.pages] == [
        page.data["scene_role"] for page in direct_plan.pages
    ]


def test_story_plan_supports_nine_pages_when_requested() -> None:
    request = PicturebookPlanRequest(
        target_word="apple",
        generation_mode="story_narrative_v1",
        primary_learning_word="brave",
        target_vocabulary=["apple", "friend"],
        page_count=9,
        target_duration_seconds=60,
    )

    plan = build_story_plan(request, _source_reference())

    assert len(plan.pages) == 9
    assert plan.pages[-1].data["scene_role"] == "review"
    assert plan.pages[-2].data["scene_role"] in {"reflection", "celebration"}


def test_short_story_reconnects_states_and_accepts_review_after_resolution() -> None:
    request = PicturebookPlanRequest(
        target_word="happy",
        target_word_cn="开心",
        generation_mode="story_narrative_v1",
        primary_learning_word="happy",
        target_vocabulary=["bunny", "rain", "boots"],
        page_count=7,
    )

    plan = build_story_plan(request, None)

    assert plan.pages[-2].data["scene_role"] == "resolution_action"
    assert plan.pages[-1].data["scene_role"] == "review"
    assert plan.pages[-1].data["previous_state"] == plan.pages[-2].data["next_state"]
    assert not [issue for issue in validate_continuity(plan) if issue["severity"] == "error"]
    assert not [issue for issue in validate_script_quality(plan) if issue["severity"] == "error"]
