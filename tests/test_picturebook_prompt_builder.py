from types import SimpleNamespace

from taletoon.picturebook.prompt_builder import build_picturebook_image_prompt


def test_build_picturebook_image_prompt_contains_required_sections() -> None:
    project = SimpleNamespace(
        title="土豆幼儿英语绘本",
        target_word="potato",
        target_word_cn="土豆",
        age_range="3-5",
        aspect_ratio="9:16",
        character_bible={
            "protagonist": "same preschool child, round face, yellow hoodie",
            "mascot": "same smiling potato mascot",
        },
        style_bible={
            "style": "cute 3D cartoon, clay-like soft texture",
            "palette": "warm pastel beige, soft yellow, potato brown",
        },
        safety_rules={"rule": "child-safe objects only"},
        settings={},
    )
    page = SimpleNamespace(
        page_no=1,
        time_range="00:00-00:03",
        learning_goal="认识 potato",
        english_sentence="This is a potato.",
        chinese_gloss="这是一个土豆。",
        visual_prompt="child points at a potato on a classroom table",
        camera_prompt="medium shot",
        action_prompt="child smiles and points at the object",
        negative_prompt="no watermark, no logo",
        subtitle_position="bottom",
        data={},
    )

    prompt = build_picturebook_image_prompt(project, page)

    assert prompt.version == "picturebook_gpt_image_2_v1"
    assert "\n" in prompt.provider_prompt
    assert '"type": "Toddler English picturebook page"' in prompt.provider_prompt
    assert '"target_word": "potato"' in prompt.provider_prompt
    assert '"learning_sentence": "This is a potato."' in prompt.provider_prompt
    assert "character_consistency" in prompt.sections
    assert "text_policy" in prompt.sections
    assert "do not render any text" in prompt.provider_prompt
    assert prompt.copy_text == prompt.provider_prompt


def test_crayon_template_prompt_uses_reference_style_and_safe_subtitle_area() -> None:
    project = SimpleNamespace(
        title="土豆幼儿英语绘本",
        target_word="potato",
        target_word_cn="土豆",
        age_range="3-5",
        aspect_ratio="9:16",
        character_bible={
            "mascot_identity": "one consistent cute potato mascot",
            "face_shape": "round friendly eyes and small smile",
            "body_shape": "simple oval potato body",
            "consistency_rules": "same potato body, face, outline, and childlike crayon style on every page",
        },
        style_bible={
            "template_id": "crayon_object_learning_v1",
            "art_style": "hand-drawn toddler picturebook illustration",
            "line_style": "rough black crayon outline",
            "texture": "visible wax crayon strokes and warm paper grain",
            "palette": "sky blue, grass green, potato brown, fries yellow",
            "subtitle_style": {"mode": "bilingual_integrated", "position": "top_left"},
        },
        safety_rules={},
        settings={},
    )
    page = SimpleNamespace(
        page_no=1,
        time_range="00:00-00:03",
        learning_goal="识别",
        english_sentence="This is a potato.",
        chinese_gloss="这是一个土豆。",
        visual_prompt="the potato mascot stands on a simple green grass field",
        camera_prompt="storybook wide shot",
        action_prompt="potato smiles and waves",
        negative_prompt="",
        subtitle_position="top_left",
        data={},
    )

    prompt = build_picturebook_image_prompt(project, page)

    assert "hand-drawn toddler picturebook illustration" in prompt.provider_prompt
    assert "rough black crayon outline" in prompt.provider_prompt
    assert "visible wax crayon strokes" in prompt.provider_prompt
    assert "top-left subtitle safe area" in prompt.provider_prompt
    assert "no 3D render" in prompt.negative_prompt
    assert "no clay texture" in prompt.negative_prompt
    assert prompt.sections["text_policy"]["app_overlay"].startswith("the bilingual subtitle")


def test_fairy_tale_prompt_uses_frame_constraints_not_learning_defaults() -> None:
    project = SimpleNamespace(
        generation_mode="fairy_tale_comic_v2",
        target_word="",
        target_word_cn="",
        age_range="3-5",
        aspect_ratio="9:16",
        character_bible={"pig_1": "round pink pig", "wolf": "gray wolf"},
        style_bible={"art_direction": "hand-painted storybook illustration"},
        safety_rules={},
        settings={},
    )
    page = SimpleNamespace(
        english_sentence="The brick house stayed strong.",
        visual_prompt="The brick house stayed strong.",
        camera_prompt="wide shot",
        action_prompt="wolf blows at the brick house",
        negative_prompt="",
        subtitle_position="top",
        data={
            "characters_on_screen": [{"character_id": "pig_1"}, {"character_id": "wolf"}],
            "location": "砖屋外部",
            "visual_constraints": {"aspect_ratio": "9:16"},
        },
    )

    prompt = build_picturebook_image_prompt(project, page)

    assert '"protagonist": "same preschool child' not in prompt.provider_prompt.lower()
    assert '"environment": "warm preschool classroom' not in prompt.provider_prompt.lower()
    assert '"mascot": "same smiling learning object' not in prompt.provider_prompt.lower()
    assert "砖屋外部" in prompt.provider_prompt
