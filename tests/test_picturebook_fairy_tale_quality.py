from types import SimpleNamespace

from taletoon.picturebook.fairy_tale_planner import build_fairy_tale_plan
from taletoon.picturebook.fairy_tale_quality import validate_fairy_tale_structure
from taletoon.picturebook.schemas import PicturebookPlanRequest


def test_fairy_tale_quality_accepts_complete_story():
    plan = build_fairy_tale_plan(
        PicturebookPlanRequest(
            generation_mode="story_narrative_v1",
            story_template_id="little_red_riding_hood",
            target_word="safe",
            age_range="5-7",
            page_count=10,
        ),
        None,
    )
    assert validate_fairy_tale_structure(plan) == []


def test_fairy_tale_quality_reports_missing_beat_and_empty_action():
    page = SimpleNamespace(
        page_no=1, action_prompt="", data={"story_template_id": "three_little_pigs", "story_beat_id": "setup"}
    )
    plan = SimpleNamespace(pages=[page])
    issues = validate_fairy_tale_structure(plan)
    assert {item["code"] for item in issues} >= {"story.missing_required_beat", "story.empty_action"}
