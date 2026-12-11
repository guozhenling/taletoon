"""Canonical character appearance: from the adaptation LLM to the design-sheet prompt."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
from taletoon.db.models import FairyTaleCharacterDesignSheet
from taletoon.picturebook.character_design_prompts import build_character_design_prompt, character_kind
from taletoon.picturebook.comic_panel_service import create_visual_version
from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import LEGACY_WARDROBE_PLACEHOLDER, CharacterAppearance
from taletoon.picturebook.fairy_tale_prompts import build_adaptation_prompt
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft

PIG_LOOK = {
    "kind": "creature",
    "age": "young",
    "build": "small and round",
    "face_and_hair": "pink snout, floppy ears",
    "outfit": "straw-yellow dungarees",
    "palette": ["pink", "straw yellow", "sky blue"],
    "signature_props": ["bundle of straw"],
}


def _adaptation_with_appearance(_messages, **_kwargs):  # noqa: ANN001
    source = get_fairy_tale_source("three_little_pigs")
    bible = [character.model_dump() for character in source.characters]
    bible[0]["appearance"] = PIG_LOOK
    bible[1]["appearance"] = "not an object"  # malformed model output must not fail the adaptation
    return {
        "full_synopsis": "完整故事。",
        "story_map": [beat.model_dump() for beat in source.source_beats],
        "character_bible": bible,
    }


def test_adaptation_prompt_asks_for_a_canonical_drawable_appearance() -> None:
    messages = build_adaptation_prompt(
        {"source_id": "x", "beats": []}, age_range="3-5", narration_language="zh", pacing_preference="long"
    )
    user = messages[-1]["content"]
    assert '"appearance": {"kind": "person|creature|object"' in user
    assert "唯一标准外貌" in user


def test_adaptation_keeps_model_appearance_and_tolerates_malformed_entries() -> None:
    draft = build_adaptation_draft(
        source_id="three_little_pigs", age_range="3-5", chat_json_fn=_adaptation_with_appearance
    )

    first, second = draft.character_bible[0], draft.character_bible[1]
    assert first.appearance.outfit == "straw-yellow dungarees"
    assert first.appearance.kind == "creature"
    assert second.appearance.is_empty()


def test_visual_version_spec_carries_appearance_instead_of_a_placeholder() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[
                {"character_id": "pig_one", "name": "第一只小猪", "role": "builder", "appearance": PIG_LOOK},
                {"character_id": "lamp", "name": "The Magic Lamp", "role": "wish-granting object"},
            ],
            style_preset="storybook_comic_v1",
        )
        specs = {
            sheet.character_id: sheet.design_spec_json
            for sheet in session.query(FairyTaleCharacterDesignSheet).filter_by(
                visual_version_id=version.visual_version_id
            )
        }

    assert specs["pig_one"]["wardrobe"] == "straw-yellow dungarees"
    assert specs["pig_one"]["palette"] == ["pink", "straw yellow", "sky blue"]
    assert specs["pig_one"]["kind"] == "creature"
    assert specs["lamp"]["kind"] == "object"
    assert "shape" in specs["lamp"]["forbidden_changes"]
    assert all(spec["wardrobe"] != LEGACY_WARDROBE_PLACEHOLDER for spec in specs.values())


def test_sheet_prompt_describes_the_look_in_plain_english() -> None:
    prompt = build_character_design_prompt(
        style_preset="storybook_comic_v1",
        character_id="pig_one",
        form_key="default",
        design_spec={"name": "第一只小猪", "role": "builder", "kind": "creature", "appearance": PIG_LOOK},
    )

    assert "Subject: Pig One" in prompt
    assert "Outfit: straw-yellow dungarees." in prompt
    assert "Main colours: pink, straw yellow, sky blue." in prompt
    assert "bright flat colours" in prompt  # the preset is expanded into a real style
    assert "storybook_comic_v1" not in prompt


def test_legacy_placeholder_spec_never_reaches_the_prompt() -> None:
    prompt = build_character_design_prompt(
        style_preset="european_fairy_tale_comic_v1",
        character_id="athena",
        form_key="default",
        design_spec={
            "name": "雅典娜",
            "role": "Divine protector",
            "wardrobe": LEGACY_WARDROBE_PLACEHOLDER,
            "palette": [],
            "props": [],
            "visual_style": "",
            "reference_report_id": None,
        },
    )

    assert LEGACY_WARDROBE_PLACEHOLDER not in prompt
    assert "design an original, simple and instantly recognisable look" in prompt
    assert "Subject: Athena" in prompt
    assert ": ." not in prompt and "None" not in prompt and "athena;" not in prompt


def test_object_sheet_uses_the_object_template() -> None:
    prompt = build_character_design_prompt(
        style_preset="storybook_comic_v1",
        character_id="lamp",
        form_key="default",
        design_spec={
            "name": "The Magic Lamp",
            "kind": "object",
            "appearance": {"kind": "object", "outfit": "small brass oil lamp with a curled spout"},
        },
    )

    assert "showing the object three times" in prompt
    assert "Form: small brass oil lamp with a curled spout." in prompt
    assert "full-body" not in prompt and "hairstyle" not in prompt


def test_kind_is_inferred_from_name_only_when_no_appearance_exists() -> None:
    assert character_kind({"character_id": "ring", "name": "The Magic Ring"}) == "object"
    assert (
        character_kind({"character_id": "c1", "name": "Ashputtel", "role": "girl who lost a golden ball"}) == "person"
    )
    explicit = CharacterAppearance(kind="creature", outfit="green coat")
    assert character_kind({"character_id": "lamp", "name": "Lamp"}, explicit) == "creature"
