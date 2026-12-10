from __future__ import annotations

from taletoon.picturebook.continuity import has_blocking_issues, validate_continuity, validate_picturebook_continuity
from taletoon.picturebook.prompt_builder import build_picturebook_image_prompt
from taletoon.picturebook.schemas import PicturebookPageDraft, PicturebookPlan


def _build_plan(*pages: PicturebookPageDraft) -> PicturebookPlan:
    plan = PicturebookPlan(
        character_bible={
            "protagonist": "same little bear with a red scarf",
            "mascot": "same blue bird friend",
            "props": ["apple basket", "leaf clue"],
        },
        style_bible={
            "art_direction": "warm preschool storybook",
            "layout": "vertical 9:16, clean subtitle area",
            "scene_environment": "sunny garden with apple tree",
        },
        safety_rules={"age": "3-5"},
        pages=list(pages),
        bgm_prompt="soft ukulele",
        voice_prompt="gentle narrator",
        negative_prompt="no copied face",
    )
    for page in plan.pages:
        prompt = build_picturebook_image_prompt(plan, page)
        page.data = {
            **(page.data or {}),
            "prompt_sections": prompt.sections,
        }
    return plan


def test_validate_picturebook_continuity_returns_no_issues_for_consistent_story_pages() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:05",
            learning_goal="人物登场",
            english_sentence="Little Bear is brave.",
            chinese_gloss="小熊很勇敢。",
            tts_text="Little Bear is brave.",
            visual_prompt="same little bear with a red scarf stands in a sunny garden beside an apple basket and a blue bird friend",
            camera_prompt="wide garden shot",
            action_prompt="Little Bear waves at the blue bird.",
            data={
                "scene_role": "title",
                "continuity_props": ["apple basket", "blue bird friend"],
                "previous_state": "Little Bear is introducing the adventure.",
                "next_state": "Little Bear and the blue bird walk deeper into the sunny garden.",
                "continuity_constraints": [
                    "same little bear with a red scarf",
                    "same blue bird friend",
                    "same sunny garden with apple tree",
                ],
            },
        ),
        PicturebookPageDraft(
            page_no=2,
            time_range="0:05-0:10",
            learning_goal="场景建立",
            english_sentence="The garden is quiet.",
            chinese_gloss="花园很安静。",
            tts_text="The garden is quiet.",
            visual_prompt="same little bear with a red scarf walks through the same sunny garden with the same apple basket and blue bird friend",
            camera_prompt="medium garden shot",
            action_prompt="Little Bear looks at the apple tree.",
            data={
                "scene_role": "scene",
                "continuity_props": ["apple basket", "blue bird friend"],
                "previous_state": "Little Bear and the blue bird walk deeper into the sunny garden.",
                "next_state": "Little Bear notices a clue beside the apple tree.",
                "continuity_constraints": [
                    "same little bear with a red scarf",
                    "same blue bird friend",
                    "same sunny garden with apple tree",
                ],
            },
        ),
    )

    assert validate_continuity(plan) == []
    assert validate_picturebook_continuity(plan) == []


def test_validate_picturebook_continuity_reports_role_state_constraint_and_appearance_breaks_as_errors() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:05",
            learning_goal="人物登场",
            english_sentence="Little Bear is brave.",
            chinese_gloss="小熊很勇敢。",
            tts_text="Little Bear is brave.",
            visual_prompt="same little bear with a red scarf stands in a sunny garden beside an apple basket and a blue bird friend",
            camera_prompt="wide garden shot",
            action_prompt="Little Bear waves at the blue bird.",
            data={
                "scene_role": "title",
                "continuity_props": ["apple basket", "blue bird friend"],
                "previous_state": "Little Bear is introducing the adventure.",
                "next_state": "Little Bear and the blue bird walk deeper into the sunny garden.",
                "continuity_constraints": [
                    "same little bear with a red scarf",
                    "same blue bird friend",
                    "same sunny garden with apple tree",
                ],
            },
        ),
        PicturebookPageDraft(
            page_no=2,
            time_range="0:05-0:10",
            learning_goal="场景建立",
            english_sentence="The story jumps away.",
            chinese_gloss="故事跳走了。",
            tts_text="The story jumps away.",
            visual_prompt="same rabbit with a blue hat stands in a spaceship with a laser sword and no bird",
            camera_prompt="space action shot",
            action_prompt="The rabbit runs into the spaceship.",
            data={
                "scene_role": "review",
                "continuity_props": ["laser sword"],
                "previous_state": "A rabbit suddenly appears inside a spaceship.",
                "next_state": "The rabbit flies away alone.",
                "continuity_constraints": ["same rabbit with a blue hat", "same spaceship bridge"],
            },
        ),
    )

    issues = validate_continuity(plan)

    assert [issue["code"] for issue in issues] == [
        "continuity.role_mismatch",
        "continuity.constraint_mismatch",
        "continuity.previous_state_mismatch",
        "continuity.character_appearance_mismatch",
    ]
    assert all(issue["severity"] == "error" for issue in issues)
    assert [issue["page_no"] for issue in issues] == [2, 2, 2, 2]
    assert has_blocking_issues(issues) is True
    assert all(issue["message"] for issue in issues)
    assert all(issue["details"] for issue in issues)


def test_validate_picturebook_continuity_uses_warnings_for_missing_continuity_metadata() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:05",
            learning_goal="人物登场",
            english_sentence="Little Bear is brave.",
            chinese_gloss="小熊很勇敢。",
            tts_text="Little Bear is brave.",
            visual_prompt="same little bear with a red scarf stands in a sunny garden beside an apple basket",
            camera_prompt="wide garden shot",
            action_prompt="Little Bear waves.",
            data={},
        ),
        PicturebookPageDraft(
            page_no=2,
            time_range="0:05-0:10",
            learning_goal="场景建立",
            english_sentence="The garden is quiet.",
            chinese_gloss="花园很安静。",
            tts_text="The garden is quiet.",
            visual_prompt="same little bear with a red scarf walks in the same sunny garden",
            camera_prompt="medium garden shot",
            action_prompt="Little Bear looks around.",
            data={},
        ),
    )

    issues = validate_continuity(plan)

    assert [issue["code"] for issue in issues] == [
        "continuity.missing_continuity_constraints",
        "continuity.missing_previous_state",
        "continuity.missing_next_state",
    ]
    assert [issue["severity"] for issue in issues] == ["warning", "warning", "warning"]
    assert has_blocking_issues(issues) is False
