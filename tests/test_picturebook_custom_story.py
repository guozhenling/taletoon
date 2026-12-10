import pytest

from taletoon.picturebook.custom_story import CustomStoryInput, build_custom_story_blueprint
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.schemas import PicturebookPlanRequest
from taletoon.picturebook.story_library.schemas import validate_story_blueprint


def test_custom_story_is_normalized_to_story_blueprint():
    blueprint = build_custom_story_blueprint(
        CustomStoryInput(
            story_id="custom-lost-kite",
            title_zh="小兔找风筝",
            title_en="Bunny Finds the Kite",
            summary="A bunny loses a kite, asks for help, and finds it in a tree.",
            characters=[{"character_id": "bunny", "name": "Bunny", "role": "child", "goal": "find the kite"}],
            plot_summary="Bunny notices the missing kite, searches the meadow, faces a windy problem, asks a friend, and finds the kite.",
            ending="Bunny and the friend share the kite game.",
        )
    )
    assert validate_story_blueprint(blueprint) == []
    assert blueprint.required_beats[2].beat_id == "inciting_incident"
    assert blueprint.ending.startswith("Bunny")


def test_custom_story_rejects_missing_conflict_or_ending():
    with pytest.raises(ValueError, match="冲突"):
        build_custom_story_blueprint(
            CustomStoryInput(
                story_id="bad",
                title_zh="坏故事",
                title_en="Bad",
                summary="A short summary.",
                characters=[{"character_id": "a", "name": "A", "role": "hero", "goal": "play"}],
                plot_summary="A plays in the park.",
                ending="A is happy.",
            )
        )


def test_custom_story_enters_fairy_tale_planner():
    payload = CustomStoryInput(
        story_id="custom-lost-kite",
        title_zh="小兔找风筝",
        title_en="Bunny Finds the Kite",
        summary="A bunny loses a kite, asks for help, and finds it in a tree.",
        characters=[{"character_id": "bunny", "name": "Bunny", "role": "child", "goal": "find the kite"}],
        plot_summary="Bunny notices the missing kite, searches the meadow, faces a windy problem, asks a friend, and finds the kite.",
        ending="Bunny and the friend share the kite game.",
    )
    plan = build_picturebook_plan(
        PicturebookPlanRequest(
            generation_mode="story_narrative_v1",
            target_word="brave",
            page_count=7,
            custom_story_brief=payload.model_dump_json(),
        )
    )
    assert len(plan.pages) == 7
    assert plan.pages[0].data["story_template_id"] == payload.story_id
