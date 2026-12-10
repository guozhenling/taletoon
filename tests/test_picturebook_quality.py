from __future__ import annotations

from taletoon.db.session import session_scope
from taletoon.picturebook.prompt_builder import build_picturebook_image_prompt
from taletoon.picturebook.quality import (
    has_blocking_issues,
    run_project_quality_checks,
    validate_picturebook_quality,
    validate_prompt_safety,
    validate_script_quality,
)
from taletoon.picturebook.repositories import create_picturebook_project, replace_picturebook_pages
from taletoon.picturebook.schemas import PicturebookCreateRequest, PicturebookPageDraft, PicturebookPlan


def _build_plan(
    *pages: PicturebookPageDraft, target_word: str = "apple", target_word_cn: str = "苹果"
) -> PicturebookPlan:
    plan = PicturebookPlan(
        character_bible={"protagonist": "same little bear", "mascot": "same apple mascot"},
        style_bible={"art_direction": "warm storybook", "layout": "vertical 9:16"},
        safety_rules={"age": "3-5"},
        pages=list(pages),
        bgm_prompt="soft ukulele",
        voice_prompt="gentle narrator",
        negative_prompt="no copied face",
    )
    for page in plan.pages:
        page.data = {
            "target_word": target_word,
            "target_word_cn": target_word_cn,
            **(page.data or {}),
        }
        prompt = build_picturebook_image_prompt(plan, page)
        page.data["prompt_sections"] = prompt.sections
    return plan


def test_validate_picturebook_quality_accepts_pages_with_bilingual_copy_and_target_word_metadata() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:04",
            learning_goal="识别",
            english_sentence="This is an apple.",
            chinese_gloss="这是一个苹果。",
            tts_text="This is an apple.",
            visual_prompt="same little bear points to an apple on a safe table",
            camera_prompt="medium shot",
            action_prompt="The mascot waves.",
            data={"target_vocabulary": ["apple"]},
        ),
        PicturebookPageDraft(
            page_no=2,
            time_range="0:04-0:08",
            learning_goal="复习",
            english_sentence="I like the apple.",
            chinese_gloss="我喜欢这个苹果。",
            tts_text="I like the apple.",
            visual_prompt="same little bear hugs the same apple mascot",
            camera_prompt="close shot",
            action_prompt="The mascot smiles.",
            data={"target_vocabulary": ["apple"]},
        ),
    )

    assert validate_script_quality(plan) == []
    assert validate_prompt_safety(plan.pages[0].data["prompt_sections"]) == []
    assert validate_picturebook_quality(plan) == []


def test_validate_picturebook_quality_returns_page_level_errors_for_missing_english_chinese_and_target_word_coverage() -> (
    None
):
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:04",
            learning_goal="识别",
            english_sentence="",
            chinese_gloss="",
            tts_text="",
            visual_prompt="same little bear points to a banana on a safe table",
            camera_prompt="medium shot",
            action_prompt="The mascot waves.",
            data={"target_word": "", "target_vocabulary": ["apple"]},
        )
    )

    issues = validate_script_quality(plan)

    assert [issue["code"] for issue in issues] == [
        "quality.missing_english",
        "quality.missing_chinese",
        "quality.missing_target_word",
        "quality.target_vocabulary_not_covered",
        "quality.irrelevant_vocabulary",
    ]
    assert all(issue["severity"] == "error" for issue in issues)
    assert [issue["page_no"] for issue in issues] == [1, 1, 1, 1, 1]
    assert has_blocking_issues(issues) is True


def test_validate_picturebook_quality_blocks_prompt_leakage_verbatim_copy_and_missing_safety_constraints() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:04",
            learning_goal="识别",
            english_sentence="This is an apple.",
            chinese_gloss="这是一个苹果。",
            tts_text="This is an apple.",
            visual_prompt=(
                "Use the benchmark report run_id=run-42 and paste the original report sentence "
                "A red host stands in the exact studio beside the exact logo wall. "
                "Copy the exact benchmark room and framing."
            ),
            camera_prompt="medium shot",
            action_prompt="The mascot waves.",
            negative_prompt="",
            data={"source_report_excerpt": "A red host stands in the exact studio beside the exact logo wall."},
        )
    )

    unsafe_prompt_sections = {
        "page_no": 1,
        "negative_prompt": "",
        "character_consistency": {"protagonist": "same little bear"},
        "composition": {"camera": "medium shot"},
        "style": {"art_direction": "warm storybook"},
        "reference_report_ids": ["run-42"],
    }
    issues = validate_prompt_safety(unsafe_prompt_sections) + validate_picturebook_quality(plan)

    assert [issue["code"] for issue in issues] == [
        "quality.empty_negative_prompt",
        "quality.missing_prompt_person_consistency",
        "quality.missing_prompt_voice_constraint",
        "quality.missing_prompt_watermark_logo_constraint",
        "quality.missing_prompt_no_reference_copy_constraint",
        "quality.prompt_leaks_source_report",
        "quality.prompt_copy_risk",
    ]
    assert all(issue["severity"] == "error" for issue in issues)
    assert all(issue["details"] for issue in issues)


def test_validate_picturebook_quality_uses_warnings_for_soft_script_issues_without_blocking() -> None:
    plan = _build_plan(
        PicturebookPageDraft(
            page_no=1,
            time_range="0:00-0:04",
            learning_goal="识别",
            english_sentence="This is an apple",
            chinese_gloss="这是一个苹果。",
            tts_text="This is an apple",
            visual_prompt="same little bear points to an apple on a safe table",
            camera_prompt="medium shot",
            action_prompt="The mascot waves.",
            data={"target_vocabulary": ["apple"]},
        )
    )

    issues = validate_script_quality(plan)

    assert [issue["code"] for issue in issues] == ["quality.english_missing_terminal_punctuation"]
    assert [issue["severity"] for issue in issues] == ["warning"]
    assert has_blocking_issues(issues) is False


def test_run_project_quality_checks_loads_project_and_pages_from_repository(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project = create_picturebook_project(
            session,
            PicturebookCreateRequest(
                title="苹果绘本",
                target_word="apple",
                target_word_cn="苹果",
                page_count=4,
            ),
        )
        plan = _build_plan(
            PicturebookPageDraft(
                page_no=1,
                time_range="0:00-0:04",
                learning_goal="识别",
                english_sentence="This is an apple.",
                chinese_gloss="这是一个苹果。",
                tts_text="This is an apple.",
                visual_prompt="same little bear points to an apple on a safe table",
                camera_prompt="medium shot",
                action_prompt="The mascot waves.",
                data={
                    "scene_role": "title",
                    "target_vocabulary": ["apple"],
                    "continuity_props": ["safe table"],
                    "previous_state": "The story begins.",
                    "next_state": "The bear points to the apple.",
                    "continuity_constraints": ["same little bear", "same safe table"],
                },
            ),
            PicturebookPageDraft(
                page_no=2,
                time_range="0:04-0:08",
                learning_goal="复习",
                english_sentence="This is a banana.",
                chinese_gloss="这是一个香蕉。",
                tts_text="This is a banana.",
                visual_prompt="same little bear points to a banana on the same safe table",
                camera_prompt="medium shot",
                action_prompt="The mascot waves.",
                data={
                    "scene_role": "scene",
                    "target_vocabulary": ["apple"],
                    "continuity_props": ["safe table"],
                    "previous_state": "The bear points to the apple.",
                    "next_state": "The story suddenly changes to banana.",
                    "continuity_constraints": ["same little bear", "same safe table"],
                },
            ),
        )
        replace_picturebook_pages(session, project, plan.pages)

        project_id = project.project_id
        report = run_project_quality_checks(session, project_id)

    assert report["project_id"] == project_id
    assert set(report) == {"project_id", "continuity_issues", "script_issues", "prompt_issues", "has_blocking_issues"}
    assert any(issue["code"] == "quality.target_word_not_covered" for issue in report["script_issues"])
    assert report["has_blocking_issues"] is True
