from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.schemas import PicturebookPlanRequest


def test_build_picturebook_plan_creates_consistent_pages_and_prompts() -> None:
    plan = build_picturebook_plan(PicturebookPlanRequest(target_word="potato", target_word_cn="土豆", page_count=4))

    assert len(plan.pages) == 4
    assert plan.pages[0].english_sentence == "This is a potato."
    assert "No text" in plan.safety_rules["image_text"] or "no text" in plan.safety_rules["image_text"]
    assert "same smiling potato mascot" in plan.character_bible["mascot"]
    assert all("no text" in page.visual_prompt.lower() for page in plan.pages)


def test_plan_pages_include_prompt_sections_for_preview() -> None:
    plan = build_picturebook_plan(PicturebookPlanRequest(target_word="potato", target_word_cn="土豆", page_count=4))

    assert len(plan.pages) == 4
    first = plan.pages[0]
    assert first.visual_prompt
    assert first.data["provider_prompt_version"] == "picturebook_gpt_image_2_v1"
    assert "prompt_sections" in first.data
    assert first.data["prompt_sections"]["target_word"] == "potato"
    assert first.data["prompt_sections"]["target_word_cn"] == "土豆"


def test_crayon_template_generates_reference_quality_bilingual_script() -> None:
    plan = build_picturebook_plan(
        PicturebookPlanRequest(
            target_word="potato",
            target_word_cn="土豆",
            page_count=5,
            template_id="crayon_object_learning_v1",
        )
    )

    assert len(plan.pages) == 5
    assert plan.pages[0].english_sentence == "This is a potato."
    assert plan.pages[3].english_sentence == "We can make fries from potatoes."
    assert plan.pages[4].chinese_gloss == "我喜欢吃土豆。"
    assert "red色" not in "\n".join(page.chinese_gloss for page in plan.pages)
    assert plan.style_bible["template_id"] == "crayon_object_learning_v1"
    assert plan.style_bible["subtitle_style"]["mode"] == "bilingual_integrated"
