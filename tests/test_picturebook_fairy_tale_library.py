import pytest

from taletoon.picturebook.age_adaptation import resolve_age_adaptation
from taletoon.picturebook.fairy_tale_planner import build_fairy_tale_plan
from taletoon.picturebook.schemas import PicturebookPlanRequest
from taletoon.picturebook.story_library import get_story_template, get_story_templates
from taletoon.picturebook.story_library.schemas import validate_story_blueprint


def test_builtin_story_catalog_has_three_complete_safe_skeletons():
    templates = get_story_templates()
    assert {item.story_id for item in templates} >= {
        "three_little_pigs",
        "little_red_riding_hood",
        "ugly_duckling",
    }
    for template in templates:
        assert validate_story_blueprint(template) == []
        beat_ids = [beat.beat_id for beat in template.required_beats]
        assert beat_ids[0] == "setup"
        assert "inciting_incident" in beat_ids
        assert "resolution" in beat_ids
        assert beat_ids[-1] == "review"


def test_story_blueprint_does_not_hardcode_age_range():
    template = get_story_template("three_little_pigs")
    assert not hasattr(template, "age_range")
    assert template.adaptation_policy


def test_age_adaptation_uses_existing_age_range_and_rejects_unknown():
    assert resolve_age_adaptation("3-5").max_sentence_words < resolve_age_adaptation("7-9").max_sentence_words
    with pytest.raises(ValueError, match="age_range"):
        resolve_age_adaptation("adult")


def test_fairy_tale_plan_preserves_causal_beats_and_age_policy():
    request = PicturebookPlanRequest(
        generation_mode="story_narrative_v1",
        story_template_id="three_little_pigs",
        target_word="safe",
        target_word_cn="安全",
        age_range="3-5",
        page_count=10,
        target_duration_seconds=60,
        learning_pattern="This is a safe home.",
        learning_vocabulary=["home", "strong"],
    )
    plan = build_fairy_tale_plan(request, source_reference=None)
    assert len(plan.pages) == 10
    assert [page.data["story_beat_id"] for page in plan.pages] == [
        "setup",
        "desire",
        "inciting_incident",
        "attempt_one",
        "failure_one",
        "attempt_two",
        "failure_two",
        "turning_point",
        "resolution",
        "review",
    ]
    assert all(page.action_prompt and page.data["causal_links"] for page in plan.pages)
    assert all(page.data["age_adaptation"]["age_range"] == "3-5" for page in plan.pages)
    assert all(len(page.english_sentence.split()) <= 12 for page in plan.pages)
