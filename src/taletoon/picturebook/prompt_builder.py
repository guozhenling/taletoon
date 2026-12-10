from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

PROMPT_VERSION = "picturebook_gpt_image_2_v1"


@dataclass(frozen=True)
class PicturebookImagePrompt:
    version: str
    provider_prompt: str
    sections: dict[str, Any]
    negative_prompt: str
    text_policy: dict[str, str]
    copy_text: str


def _value(obj: Any, name: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _dict_value(obj: Any, name: str) -> dict[str, Any]:
    value = _value(obj, name, {})
    return value if isinstance(value, dict) else {}


def _format_from_aspect_ratio(aspect_ratio: str) -> str:
    mapping = {
        "9:16": "vertical 9:16 short video frame",
        "1:1": "square 1:1 picturebook frame",
        "16:9": "horizontal 16:9 short video frame",
    }
    return mapping.get(aspect_ratio, "vertical 9:16 short video frame")


def _subtitle_style_mode(project: Any, page: Any) -> str:
    page_data = _value(page, "data", {}) or {}
    page_style = page_data.get("subtitle_style")
    style_bible = _dict_value(project, "style_bible")
    project_style = style_bible.get("subtitle_style")
    settings_style = _dict_value(project, "settings").get("subtitle_style")
    for candidate in (page_style, project_style, settings_style):
        if isinstance(candidate, dict) and candidate.get("mode"):
            return str(candidate["mode"])
    generation_mode = str(_value(project, "generation_mode", "legacy") or "legacy").strip()
    if generation_mode != "legacy":
        return "storybook_yellow_top_v1"
    return "legacy_bottom_bar"


def build_picturebook_image_prompt(project: Any, page: Any) -> PicturebookImagePrompt:
    """Build the exact image-provider prompt used by page UI, assets, and reports."""
    target_word = str(_value(project, "target_word", "") or _value(page, "data", {}).get("target_word", "")).strip()
    page_data = _value(page, "data", {}) or {}
    target_word_cn = str(_value(project, "target_word_cn", "") or page_data.get("target_word_cn", "")).strip()
    age_range = str(_value(project, "age_range", "3-5") or "3-5").strip()
    aspect_ratio = str(_value(project, "aspect_ratio", "9:16") or "9:16").strip()
    subtitle_style_mode = _subtitle_style_mode(project, page)
    character_bible = _dict_value(project, "character_bible")
    style_bible = _dict_value(project, "style_bible")
    safety_rules = _dict_value(project, "safety_rules")
    is_fairy_tale = str(_value(project, "generation_mode", "") or "") == "fairy_tale_comic_v2"
    is_crayon_template = style_bible.get("template_id") == "crayon_object_learning_v1"
    use_integrated_top_subtitle = subtitle_style_mode in {"bilingual_integrated", "storybook_yellow_top_v1"}

    if is_fairy_tale:
        frame_characters = page_data.get("characters_on_screen") or []
        character_ids = [str(item.get("character_id", "")) for item in frame_characters if isinstance(item, dict)]
        design_sheets = page_data.get("character_design_sheets") or {}
        declared_designs = {
            character_id: design_sheets.get(character_id, [])
            for character_id in character_ids
            if design_sheets.get(character_id)
        }
        protagonist = (
            json.dumps(declared_designs, ensure_ascii=False)
            if declared_designs
            else ", ".join(str(character_bible.get(cid, cid)) for cid in character_ids)
            or "declared fairy-tale characters only"
        )
        mascot = "none; do not add a learning mascot or unrelated child"
        consistency = (
            "use only the characters declared for this frame; follow every supplied character design sheet, "
            "including form, face, hairstyle, wardrobe, props, and palette; never introduce an extra person"
        )
        scene_environment = str(page_data.get("location") or "outdoor fairy-tale setting")
        main_object = "only the props needed for this frame's story action"
        props = ", ".join(page_data.get("props") or []) or "minimal story props"
        layout = (
            "vertical 9:16 story frame with a clean subtitle safe area; keep key action inside the center safe area"
        )
        focus = "one clear story action, no unrelated people, toys, classroom objects, or learning cards"
        art_direction = style_bible.get("art_direction") or "hand-painted storybook illustration"
        lighting = style_bible.get("lighting", "natural outdoor story lighting")
        palette = style_bible.get("palette", "warm meadow colors")
        style_layout = "vertical 9:16 comic story frame"
        line_style = style_bible.get("line_style", "gentle illustrated linework")
        texture = style_bible.get("texture", "warm paper texture")
        text_policy = {
            "image_model_text": "do not render text, captions, logos, watermarks, UI, or subtitles inside the image",
            "app_overlay": "the application adds the approved short subtitle after image generation",
        }
        base_negative = (
            "no yellow hoodie child, no learning mascot, no toy, no classroom, no bedroom, "
            "no extra character, no distorted body, no watermark, no logo, no messy text"
        )
    elif is_crayon_template:
        protagonist = character_bible.get("protagonist", "no human protagonist unless the page explicitly needs one")
        mascot = character_bible.get(
            "mascot_identity",
            character_bible.get(
                "mascot",
                f"same smiling {target_word or 'learning object'} mascot with a friendly preschool face",
            ),
        )
        consistency = character_bible.get(
            "consistency_rules",
            "keep the same mascot body shape, face, outline thickness, crayon texture, and color palette across every page",
        )
        scene_environment = (
            "simple toddler picturebook scene with blue sky, green grass, wooden table, or safe everyday props; "
            "leave a clean top-left subtitle safe area integrated into the illustration"
        )
        main_object = (
            f"one consistent cute {target_word or 'learning'} mascot, large and easy for toddlers to recognize"
        )
        props = "only a few child-safe props that support the learning sentence; avoid visual clutter"
        layout = (
            "large mascot as the hero, simple readable silhouette, clean top-left subtitle safe area, "
            "no busy details behind the subtitle area"
        )
        focus = "stable mascot identity, simple shape language, readable mobile composition, toddler-friendly emotion"
        art_direction = (
            style_bible.get("art_style")
            or style_bible.get("art_direction")
            or "hand-drawn toddler picturebook illustration with colored-pencil and crayon texture"
        )
        lighting = style_bible.get("lighting", "soft daylight, cheerful and gentle")
        palette = style_bible.get("palette", "sky blue, grass green, warm paper white, target object colors")
        style_layout = style_bible.get("layout", "vertical mobile-first picturebook frame with generous negative space")
        line_style = style_bible.get("line_style", "rough black crayon outline")
        texture = style_bible.get("texture", "visible wax crayon strokes and warm paper grain")
        text_policy = {
            "image_model_text": "do not render any text, letters, captions, logos, watermarks, UI, or subtitles inside the image",
            "app_overlay": "the bilingual subtitle will be added later by the application inside the reserved illustrated safe area",
        }
        base_negative = (
            "no scary mood, no adult realism, no distorted hands, no misspelled text, "
            "no watermark, no logo, no clutter, no unsafe objects, no 3D render, "
            "no clay texture, no glossy toy look, no photorealism"
        )
    else:
        protagonist = character_bible.get(
            "protagonist",
            "same preschool child, round face, bright eyes, yellow hoodie",
        )
        mascot = character_bible.get(
            "mascot",
            f"same smiling {target_word or 'learning object'} mascot, friendly face, child-safe cartoon design",
        )
        consistency = character_bible.get(
            "consistency",
            "keep the same face, outfit, mascot color, mascot shape, proportions, and art style across all pages",
        )
        scene_environment = "warm preschool classroom, soft morning light, clean uncluttered background"
        main_object = f"one cute {target_word or 'learning'} object, centered and easy to recognize"
        props = "simple learning cards, soft toy blocks, child-safe objects only"
        if use_integrated_top_subtitle:
            layout = (
                "top subtitle safe area integrated into the illustration, keep character faces and main action below it, "
                "avoid busy details behind the top subtitle area"
            )
            focus = "clear readable object silhouette, strong top safe area contrast, high mobile readability"
        else:
            layout = (
                "large object in the center, child on the left, mascot on the right, "
                "bottom area reserved for application subtitle overlay"
            )
            focus = "clear readable object silhouette, high mobile readability"
        art_direction = (
            style_bible.get("style")
            or style_bible.get("art_direction")
            or "cute 3D cartoon, clay-like soft texture, toddler picturebook illustration"
        )
        lighting = style_bible.get("lighting", "soft global illumination, gentle shadows, warm highlights")
        palette = style_bible.get("palette", "warm pastel beige, soft yellow, low saturation")
        style_layout = style_bible.get(
            "layout",
            "vertical mobile-first composition with top subtitle safe area"
            if use_integrated_top_subtitle
            else "vertical mobile-first composition",
        )
        line_style = style_bible.get("line_style", "")
        texture = style_bible.get("texture", "")
        if use_integrated_top_subtitle:
            text_policy = {
                "image_model_text": "do not render any text, letters, captions, logos, watermarks, UI, or subtitles inside the image",
                "app_overlay": "the bilingual subtitle will be added later by the application inside the illustrated top safe area",
            }
        else:
            text_policy = {
                "image_model_text": "do not render any text, letters, captions, logos, watermarks, UI, or subtitles inside the image",
                "app_overlay": "the English sentence will be added later by the application",
            }
        base_negative = (
            "no scary mood, no adult realism, no distorted hands, no misspelled text, "
            "no watermark, no logo, no clutter, no unsafe objects"
        )
    visual_prompt = str(_value(page, "visual_prompt", "") or "").strip()
    camera_prompt = str(_value(page, "camera_prompt", "") or "").strip()
    action_prompt = str(_value(page, "action_prompt", "") or "").strip()
    negative_prompt = str(_value(page, "negative_prompt", "") or "").strip()
    merged_negative = ", ".join(part for part in (base_negative, negative_prompt) if part)
    sections: dict[str, Any] = {
        "type": "Toddler English picturebook page",
        "format": _format_from_aspect_ratio(aspect_ratio),
        "target_word": target_word,
        "target_word_cn": target_word_cn,
        "learning_sentence": str(_value(page, "english_sentence", "") or "").strip(),
        "age_range": age_range,
        "character_consistency": {
            "protagonist": protagonist,
            "mascot": mascot,
            "rule": consistency,
        },
        "scene": {
            "environment": scene_environment,
            "main_object": main_object,
            "visual_action": visual_prompt,
            "props": props,
        },
        "composition": {
            "camera": camera_prompt or "medium shot",
            "action": action_prompt,
            "layout": layout,
            "focus": focus,
        },
        "style": {
            "art_direction": art_direction,
            "lighting": lighting,
            "palette": palette,
            "layout": style_layout,
            "line_style": line_style,
            "texture": texture,
        },
        "text_policy": text_policy,
        "safety_rules": safety_rules,
        "negative_prompt": merged_negative,
    }
    provider_prompt = json.dumps(sections, ensure_ascii=False, indent=2)
    return PicturebookImagePrompt(
        version=PROMPT_VERSION,
        provider_prompt=provider_prompt,
        sections=sections,
        negative_prompt=merged_negative,
        text_policy=text_policy,
        copy_text=provider_prompt,
    )
