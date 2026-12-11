"""Prompt helpers for fairy-tale character design sheets.

A design sheet is the identity anchor every comic page is generated against, so
its prompt must carry a concrete, drawable appearance and a real style
description. Prompts are plain English: no internal IDs, paths or empty fields.
"""

from __future__ import annotations

import re
from typing import Any

from taletoon.picturebook.fairy_tale_models import LEGACY_WARDROBE_PLACEHOLDER, CharacterAppearance
from taletoon.picturebook.visual_style import style_description

PERSON_IDENTITY_LOCKS = ("face", "hairstyle", "body proportions", "outfit", "colours")
OBJECT_IDENTITY_LOCKS = ("shape", "material", "colours", "proportions", "decorations")

# Words that mark a non-living story object when no explicit appearance.kind exists.
_OBJECT_WORDS = frozenset(
    {"lamp", "ring", "mirror", "ball", "slipper", "slippers", "spindle", "apple", "key", "chest", "crown",
     "sword", "cloth", "fabric", "loom", "beans", "pea", "egg", "coin", "bottle", "treasure"}
)  # fmt: skip


def character_kind(character: dict[str, Any], appearance: CharacterAppearance | None = None) -> str:
    """person / creature / object, from the explicit appearance or, failing that, the name and id.

    Only the name and id are matched (whole words), so a role such as "girl who lost her golden ball"
    never turns a person into an object.
    """
    if appearance is not None and not appearance.is_empty():
        return appearance.kind
    words = set(re.split(r"[^a-z]+", " ".join(str(character.get(k) or "") for k in ("character_id", "name")).lower()))
    return "object" if words & _OBJECT_WORDS else "person"


_CJK = re.compile(r"[\u3400-\u9fff]")


def prompt_name(name: str | None, character_id: str) -> str:
    """The English name every prompt uses for a character, so sheets and pages agree.

    Image models follow English prompts best; a Chinese display name is replaced by
    the readable id (``athena`` -> ``Athena``) unless the id is a bare code like ``c1``.
    """
    display = str(name or "").strip()
    readable_id = " ".join(part for part in re.split(r"[_\-\s]+", str(character_id or "")) if part).title()
    id_is_code = not readable_id or bool(re.fullmatch(r"[A-Za-z]{0,2}\d+", str(character_id or "").strip()))
    if display and not _CJK.search(display):
        return display
    return display if id_is_code else readable_id


def identity_locks(kind: str) -> tuple[str, ...]:
    return OBJECT_IDENTITY_LOCKS if kind == "object" else PERSON_IDENTITY_LOCKS


def _appearance_from_spec(design_spec: dict[str, Any]) -> CharacterAppearance:
    appearance = CharacterAppearance.model_validate(design_spec.get("appearance") or {})
    if appearance.is_empty():
        # Visual versions created before appearance existed only carry wardrobe/props/palette.
        wardrobe = str(design_spec.get("wardrobe") or "").strip()
        appearance = CharacterAppearance.model_validate(
            {
                "kind": design_spec.get("kind") or "person",
                "outfit": "" if wardrobe == LEGACY_WARDROBE_PLACEHOLDER else wardrobe,
                "palette": design_spec.get("palette") or [],
                "signature_props": design_spec.get("props") or [],
            }
        )
    return appearance


def _look_lines(appearance: CharacterAppearance, kind: str) -> list[str]:
    if appearance.is_empty():
        subject = "object" if kind == "object" else "character"
        return [
            f"Appearance: design an original, simple and instantly recognisable look for this {subject} that fits "
            "its role and the story's setting; choose one clear silhouette and 3-4 main colours, and keep them "
            "identical in every view."
        ]
    lines = []
    for label, value in (
        ("Age", appearance.age),
        ("Build", appearance.build),
        ("Face and hair", appearance.face_and_hair),
        ("Form" if kind == "object" else "Outfit", appearance.outfit),
        ("Main colours", ", ".join(appearance.palette)),
        ("Always carries" if kind != "object" else "Details", ", ".join(appearance.signature_props)),
        ("Distinctive features", appearance.distinctive_features),
    ):
        if value:
            lines.append(f"{label}: {value}.")
    return lines


def build_character_design_prompt(
    *,
    style_preset: str,
    character_id: str,
    form_key: str,
    design_spec: dict[str, Any],
    policy_safe: bool = False,
) -> str:
    appearance = _appearance_from_spec(design_spec)
    kind = str(design_spec.get("kind") or appearance.kind or "person")
    style = style_description(style_preset, str(design_spec.get("visual_style") or ""))
    direction = str(design_spec.get("character_visual_direction") or "").strip()
    locks = ", ".join(design_spec.get("forbidden_changes") or identity_locks(kind))
    if policy_safe:
        header = [
            "Create a completely original fictional design reference sheet for a fairy-tale comic.",
            "Do not depict, imitate or resemble any existing copyrighted, trademarked or famous character; "
            "no names, franchise references, logos or recognisable signature designs.",
            f"Story function: {design_spec.get('role') or 'supporting character'}.",
        ]
    else:
        name = prompt_name(design_spec.get("name"), character_id)
        header = [
            "Create a clean design reference sheet for a fairy-tale comic short video.",
            f"Subject: {name} — {design_spec.get('role') or 'story character'}.",
        ]
    if form_key and form_key != "default":
        header.append(f"Form: {form_key} (draw only this form).")
    if kind == "object":
        layout = (
            "Layout: one wide 16:9 sheet showing the object three times — front, side and back — in three clearly "
            "separated columns, centred, at the same scale, on a plain light background."
        )
    else:
        layout = (
            "Layout: one wide 16:9 turnaround sheet with front, side and back views in three clearly separated "
            "full-body columns from left to right; head, hands and feet fully visible; plain light background."
        )
    lines = [
        *header,
        f"Art style: {style}.",
        *_look_lines(appearance, kind),
        *([f"Character direction: {direction}."] if direction else []),
        layout,
        f"Keep {locks} identical across all views.",
        "No text, captions, labels, watermarks or other characters.",
    ]
    return "\n".join(lines)
