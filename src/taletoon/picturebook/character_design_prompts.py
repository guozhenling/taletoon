"""Prompt helpers for fairy-tale character design sheets."""

from __future__ import annotations

from typing import Any


def build_character_design_prompt(
    *,
    style_preset: str,
    character_id: str,
    form_key: str,
    design_spec: dict[str, Any],
    policy_safe: bool = False,
) -> str:
    name = design_spec.get("name") or character_id
    role = design_spec.get("role") or ""
    wardrobe = design_spec.get("wardrobe") or "fixed fairy-tale costume"
    forbidden = ", ".join(design_spec.get("forbidden_changes") or [])
    visual_style = design_spec.get("visual_style") or ""
    character_visual_direction = design_spec.get("character_visual_direction") or ""
    reference_report_id = design_spec.get("reference_report_id") or ""
    if policy_safe:
        return (
            "Create a completely original fictional character design reference image for a fairy-tale comic. "
            "Do not depict, imitate, or resemble any existing copyrighted, trademarked, or famous character. "
            "Do not include character names, franchise references, logos, or recognizable signature designs.\n"
            "Canvas: horizontal landscape 16:9 turnaround sheet, wide layout, no cropping.\n"
            f"Style preset: {style_preset}; form: {form_key}.\n"
            f"Character function: {role}.\n"
            "Required layout: one original character turnaround sheet containing front view, side view, and back view "
            "in three clearly separated full-body columns from left to right.\n"
            f"Fixed wardrobe and props: {wardrobe}.\n"
            f"Visual direction: {visual_style}.\n"
            f"Character visual direction: {character_visual_direction}.\n"
            f"Do not change across views: {forbidden}.\n"
            "Use a plain light background, full body in every view including head, hands, and feet, consistent proportions, "
            "no captions, no watermark, no extra characters."
        )
    return (
        "Create a clean character design reference image for a fairy-tale comic short video.\n"
        "Canvas: horizontal landscape 16:9 turnaround sheet, wide layout, no cropping.\n"
        f"Style preset: {style_preset}.\n"
        f"Character id: {character_id}; name: {name}; role: {role}; form: {form_key}.\n"
        "Required layout: one character turnaround sheet containing front view, side view, and back view in three clearly separated full-body columns from left to right.\n"
        f"Fixed wardrobe and props: {wardrobe}.\n"
        f"Visual direction: {visual_style}.\n"
        f"Character visual direction: {character_visual_direction}.\n"
        f"Traceable reference report: {reference_report_id}.\n"
        f"Do not change across views: {forbidden}.\n"
        "Use a plain light background, full body in every view including head, hands, and feet, consistent proportions, no captions, no watermark, no extra characters."
    )
