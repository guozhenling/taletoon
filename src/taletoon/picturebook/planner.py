from __future__ import annotations

from taletoon.picturebook.prompt_builder import PROMPT_VERSION, build_picturebook_image_prompt
from taletoon.picturebook.schemas import PicturebookPageDraft, PicturebookPlan, PicturebookPlanRequest
from taletoon.picturebook.script_quality import build_reference_script_pages, build_word_profile
from taletoon.picturebook.templates import PicturebookTemplate, get_template

_WORD_TRAITS = {
    "potato": {"cn": "土豆", "color": "brown", "shape": "oval", "use": "fries"},
    "apple": {"cn": "苹果", "color": "red", "shape": "round", "use": "juice"},
    "banana": {"cn": "香蕉", "color": "yellow", "shape": "curved", "use": "snack"},
}


def _traits(word: str, word_cn: str) -> dict[str, str]:
    base = _WORD_TRAITS.get(word.lower(), {})
    return {
        "cn": word_cn or base.get("cn", word),
        "color": base.get("color", "bright"),
        "shape": base.get("shape", "simple"),
        "use": base.get("use", "snack"),
    }


def _base_visual_prompt(word: str, traits: dict[str, str]) -> str:
    return (
        "consistent cute 3D cartoon toddler English picturebook style, "
        "one friendly child protagonist and one smiling mascot, soft classroom lighting, "
        f"clear {word} object, {traits['color']} color accents, rounded safe shapes, "
        "clean background, no text inside the image, vertical short video composition"
    )


def _crayon_visual_prompt(word: str) -> str:
    return (
        "consistent childlike crayon and colored-pencil illustration, rough black hand-drawn outline, "
        f"same anthropomorphic {word} character, visible crayon strokes and paper grain, "
        "simple blue sky or everyday child-safe background, clean top-left subtitle safe area, no text inside the image"
    )


def build_picturebook_plan(
    request: PicturebookPlanRequest,
    template: PicturebookTemplate | None = None,
    source_asset: dict | None = None,
) -> PicturebookPlan:
    """Create deterministic pages/prompts that can later be improved by LLM.

    The MVP intentionally avoids a hidden LLM dependency: a stable planner gives
    tests and operators a reliable baseline, while source_asset can inject style
    notes from local video analysis.
    """
    if request.generation_mode == "story_narrative_v1":
        if request.story_template_id or request.custom_story_brief:
            from taletoon.picturebook.fairy_tale_planner import build_fairy_tale_plan

            return build_fairy_tale_plan(request, source_asset)
        from taletoon.picturebook.story_planner import build_story_plan

        return build_story_plan(request, source_asset)
    if request.generation_mode == "simple_theme_v1":
        from taletoon.picturebook.theme_planner import build_theme_plan

        return build_theme_plan(request, source_asset)

    template = template or get_template(request.template_id)
    word = request.target_word.strip().lower()
    profile = build_word_profile(word, request.target_word_cn)
    traits = _traits(word, profile.word_cn)
    style_notes = ""
    if source_asset:
        style_notes = str(source_asset.get("style_summary") or source_asset.get("visual_style") or "").strip()
    is_crayon_template = template.template_id == "crayon_object_learning_v1"
    default_subtitle_style = (
        {"mode": "bilingual_integrated", "position": "top_left"}
        if is_crayon_template
        else {"mode": "legacy_bottom_bar", "position": "bottom"}
    )
    subtitle_style = request.subtitle_style or default_subtitle_style
    base_prompt = _crayon_visual_prompt(word) if is_crayon_template else _base_visual_prompt(word, traits)
    if style_notes:
        base_prompt += f", inspired by this analyzed video style: {style_notes}"

    if is_crayon_template:
        script_pages = build_reference_script_pages(profile, request.page_count)
        cameras = [
            "full body shot, potato character standing on green grass under blue sky",
            "medium shot, character holds a simple color card beside the object",
            "centered full body shot, character shape is clear against a plain background",
            "table scene, character chef moment with simple fries plate",
            "happy ending shot, character rides or waves in a playful everyday scene",
        ]
        actions = [
            f"The {word} character smiles and waves at the viewer.",
            f"The {word} character proudly shows its color.",
            f"The {word} character stands still so the shape is easy to see.",
            f"The {word} character points to the food made from {profile.plural_word}.",
            f"The {word} character celebrates the favorite food sentence.",
        ]
        page_specs = [
            (
                f"0:{index * 3:02d}-0:{(index + 1) * 3:02d}",
                script_page.learning_goal,
                script_page.english,
                script_page.chinese,
                cameras[index] if index < len(cameras) else "simple review shot, character faces the viewer",
                actions[index] if index < len(actions) else f"The {word} character invites the viewer to repeat.",
                script_page.tts_text,
                script_page.quality_warnings,
            )
            for index, script_page in enumerate(script_pages)
        ]
    else:
        page_specs = [
            (
                "0:00-0:03",
                template.page_goals[0] if len(template.page_goals) > 0 else "认识物体",
                f"This is {profile.article_phrase}.",
                f"这是一个{traits['cn']}。",
                "medium shot, child points at the object on a table",
                "The mascot waves and the object gently pops into view.",
                f"This is {profile.article_phrase}.",
                [],
            ),
            (
                "0:03-0:06",
                template.page_goals[1] if len(template.page_goals) > 1 else "认识颜色",
                f"The {word} is {profile.color_en}.",
                f"{traits['cn']}是{profile.color_cn}的。",
                "close-up shot, object fills the center with color cue props",
                "Soft sparkle motion around the object color area.",
                f"The {word} is {profile.color_en}.",
                [],
            ),
            (
                "0:06-0:09",
                template.page_goals[2] if len(template.page_goals) > 2 else "认识形状",
                f"It is {profile.shape_en}.",
                f"它是{profile.shape_cn}。",
                "side shot, simple shape card behind the object",
                "The child traces the shape in the air.",
                f"It is {profile.shape_en}.",
                [],
            ),
            (
                "0:09-0:12",
                template.page_goals[3] if len(template.page_goals) > 3 else "生活应用",
                f"I like {profile.food_en}.",
                f"我喜欢{profile.food_cn}。",
                "wide cheerful ending shot, child and mascot celebrate together",
                "Gentle bounce ending with a happy educational feeling.",
                f"I like {profile.food_en}.",
                [],
            ),
        ]
    selected = page_specs[: request.page_count]
    while len(selected) < request.page_count:
        selected.append(
            (
                f"0:{len(selected) * 3:02d}-0:{(len(selected) + 1) * 3:02d}",
                "复习",
                f"Say {word}!",
                f"一起说 {word}！",
                "repeat learning card shot with child smiling",
                "The mascot invites the viewer to repeat.",
                f"Say {word}!",
                [],
            )
        )

    pages = [
        PicturebookPageDraft(
            page_no=index + 1,
            time_range=time_range,
            learning_goal=goal,
            english_sentence=sentence,
            chinese_gloss=gloss,
            tts_text=tts_text,
            visual_prompt=f"{base_prompt}. Shot {index + 1}: {camera}.",
            camera_prompt=camera,
            action_prompt=action,
            negative_prompt=(
                "photorealistic adult, scary expression, messy text, misspelled words, "
                "unsafe objects, distorted hands, low quality"
            ),
            data={
                "source": "deterministic_template",
                "target_word": word,
                "target_word_cn": traits["cn"],
                "template_id": template.template_id,
                "subtitle_style": subtitle_style,
                "english_quality_checks": warnings,
                "chinese_quality_checks": warnings,
            },
        )
        for index, (time_range, goal, sentence, gloss, camera, action, tts_text, warnings) in enumerate(selected)
    ]
    if is_crayon_template:
        character_bible = {
            "mascot_identity": f"same anthropomorphic {word} character with tiny arms and legs",
            "face_shape": "simple smiling face with dot eyes",
            "body_shape": f"{word} body silhouette stays consistent across pages",
            "consistency_rules": "same face, body shape, color, outline thickness, limb style, and expression family",
        }
        style_bible = {
            "template_id": "crayon_object_learning_v1",
            "art_style": "childlike crayon and colored-pencil illustration",
            "line_style": "rough black hand-drawn outline",
            "palette": "sky blue, grass green, warm potato yellow-brown, soft paper white",
            "texture": "visible crayon strokes and paper grain",
            "layout": "vertical 9:16 with top-left subtitle safe area",
            "subtitle_style": subtitle_style,
            "background_rules": "simple uncluttered childlike scene with top-left subtitle safe area",
        }
        bgm_prompt = "gentle ukulele, soft hand-clap, and light xylophone children's background music, low volume"
        voice_prompt = "bright lively preschool English narration, clear but not slow, friendly repetition"
        negative_prompt = "no 3D render, no clay texture, no glossy toy look, no photorealism, no scary mood"
    else:
        character_bible = {
            "protagonist": "same preschool child, round face, bright eyes, yellow hoodie",
            "mascot": f"same smiling {word} mascot, friendly face, child-safe cartoon design",
            "consistency": "keep character face, clothing, mascot color and proportions identical across every page",
        }
        style_bible = {
            "style": "cute 3D cartoon, toddler English picturebook, soft clay-like texture",
            "palette": "warm pastel colors, high clarity, no clutter",
            "layout": "vertical 9:16, large object center, subtitle reserved at bottom",
            "subtitle_style": subtitle_style,
        }
        bgm_prompt = "soft xylophone and ukulele toddler learning background music, cheerful, low volume"
        voice_prompt = "warm slow toddler English teacher voice, clear pronunciation, friendly pauses"
        negative_prompt = "no scary mood, no violent props, no messy text, no brand logos"
    plan = PicturebookPlan(
        character_bible=character_bible,
        style_bible=style_bible,
        safety_rules={
            "age": request.age_range,
            "language": "simple sentence, one target phrase per page",
            "image_text": "model image should contain no text; the app overlays verified subtitles later",
        },
        pages=pages,
        bgm_prompt=bgm_prompt,
        voice_prompt=voice_prompt,
        negative_prompt=negative_prompt,
    )
    for page in plan.pages:
        prompt = build_picturebook_image_prompt(plan, page)
        page.data = {
            **(page.data or {}),
            "provider_prompt_version": PROMPT_VERSION,
            "prompt_sections": prompt.sections,
        }
    return plan
