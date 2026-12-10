from __future__ import annotations

from pydantic import ValidationError
import pytest

from taletoon.picturebook.continuity import validate_continuity
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.quality import validate_script_quality
from taletoon.picturebook.schemas import PicturebookPlanRequest
from taletoon.picturebook.theme_planner import build_theme_plan


def _source_reference() -> dict:
    return {
        "source_reports": [{"run_id": "theme-run", "title": "Color lesson", "status": "success"}],
        "common_patterns": {"style_summaries": ["bright paper cutout classroom"]},
        "audio_pattern": {"delivery_style": "warm guided delivery", "tempo": "slow"},
        "generation_constraints": {"negative_prompt": "No watermark, logo, copied face, or copied voice."},
    }


def test_theme_plan_covers_each_target_word_with_consistent_sentence_pattern_and_review() -> None:
    request = PicturebookPlanRequest(
        target_word="colors",
        generation_mode="simple_theme_v1",
        topic_name="Summer Colors",
        primary_learning_word="red",
        target_vocabulary=["red", "yellow", "blue", "green"],
        target_duration_seconds=30,
    )

    plan = build_theme_plan(request, _source_reference())

    assert 5 <= len(plan.pages) <= 8
    body_pages = plan.pages[1:5]
    assert [page.english_sentence for page in body_pages] == [
        "I see red.",
        "I see yellow.",
        "I see blue.",
        "I see green.",
    ]
    assert all(page.chinese_gloss for page in plan.pages)
    assert len([page.english_sentence for page in plan.pages]) == len([page.chinese_gloss for page in plan.pages])
    assert plan.pages[-1].data["scene_role"] == "review"
    assert plan.pages[-1].english_sentence == "Say red, yellow, blue, and green."
    assert plan.pages[-1].data["quality_checks"]["covered_vocabulary"] == ["red", "yellow", "blue", "green"]
    assert plan.pages[-1].data["quality_checks"]["sentence_pattern"] == "I see {word}."
    assert plan.pages[-1].data["quality_checks"]["review_page"] is True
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
        assert page.data["reference_report_ids"] == ["theme-run"]


def test_theme_plan_uses_first_vocabulary_word_when_primary_learning_word_is_missing_and_dispatches() -> None:
    request = PicturebookPlanRequest(
        target_word="colors",
        generation_mode="simple_theme_v1",
        topic_name="Summer Colors",
        target_vocabulary=["red", "yellow", "blue"],
        page_count=5,
        target_duration_seconds=25,
    )

    direct_plan = build_theme_plan(request, _source_reference())
    dispatched_plan = build_picturebook_plan(request, source_asset=_source_reference())

    assert len(direct_plan.pages) == 5
    assert direct_plan.pages[1].english_sentence == "I see red."
    assert direct_plan.pages[-1].time_range == "0:20-0:25"
    assert [page.english_sentence for page in dispatched_plan.pages] == [
        page.english_sentence for page in direct_plan.pages
    ]


def test_theme_plan_expands_short_requested_page_count_to_cover_all_words() -> None:
    request = PicturebookPlanRequest(
        target_word="colors",
        generation_mode="simple_theme_v1",
        topic_name="Summer Colors",
        target_vocabulary=["red", "yellow", "blue", "green"],
        page_count=5,
    )

    plan = build_theme_plan(request, _source_reference())

    assert len(plan.pages) == 6
    assert [page.data["learning_targets"][0] for page in plan.pages[1:-1]] == [
        "red",
        "yellow",
        "blue",
        "green",
    ]


def test_theme_plan_requires_learning_word_or_vocabulary() -> None:
    with pytest.raises(ValidationError, match="simple_theme_v1"):
        PicturebookPlanRequest(
            target_word="colors",
            generation_mode="simple_theme_v1",
            primary_learning_word=" ",
            target_vocabulary=[" "],
        )


def test_theme_plan_counts_primary_learning_word_in_vocabulary_limit() -> None:
    with pytest.raises(ValidationError, match="最多支持 6 个目标词"):
        PicturebookPlanRequest(
            target_word="colors",
            generation_mode="simple_theme_v1",
            primary_learning_word="red",
            target_vocabulary=["yellow", "blue", "green", "orange", "purple", "pink"],
        )


def test_theme_quality_checks_each_learning_page_without_blocking_intro_or_review() -> None:
    request = PicturebookPlanRequest(
        target_word="colors",
        generation_mode="simple_theme_v1",
        topic_name="Garden Colors",
        primary_learning_word="red",
        target_vocabulary=["red", "yellow", "blue", "green"],
    )

    plan = build_theme_plan(request, None)

    assert validate_script_quality(plan) == []
