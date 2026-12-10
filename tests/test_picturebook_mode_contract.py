import pytest

from taletoon.picturebook.configuration import get_mode_config, validate_mode_payload


def test_mode_config_exposes_distinct_required_and_optional_fields():
    story = get_mode_config("story_narrative_v1")
    theme = get_mode_config("simple_theme_v1")
    legacy = get_mode_config("legacy")

    assert "story_template_id" in story.optional_fields
    assert "topic_brief" in story.required_fields
    assert "primary_learning_word" in theme.required_any_of[0]
    assert "target_vocabulary" in theme.required_any_of[0]
    assert "story_template_id" not in legacy.allowed_fields
    assert story.allowed_template_ids != legacy.allowed_template_ids


def test_validate_mode_payload_rejects_irrelevant_fields_and_missing_theme_target():
    with pytest.raises(ValueError, match="story_template_id"):
        validate_mode_payload("legacy", {"target_word": "apple", "story_template_id": "three_little_pigs"})

    with pytest.raises(ValueError, match="primary_learning_word|target_vocabulary"):
        validate_mode_payload("simple_theme_v1", {"target_word": "apple"})


def test_validate_mode_payload_accepts_legacy_minimum():
    result = validate_mode_payload("legacy", {"target_word": "apple", "template_id": "object_intro_4_shots"})
    assert result["generation_mode"] == "legacy"


def test_mode_display_config_matches_mode_contract_and_minimum_forms():
    from taletoon.picturebook.configuration import get_mode_display_config

    story = get_mode_display_config("story_narrative_v1")
    theme = get_mode_display_config("simple_theme_v1")
    legacy = get_mode_display_config("legacy")

    assert "topic_brief" in story["core_fields"]
    assert "learning_pattern" in story["advanced_fields"]
    assert "target_word" in theme["core_fields"]
    assert "topic_brief" not in theme["core_fields"]
    assert "target_word" in legacy["core_fields"]
    assert "topic_brief" not in legacy["allowed_fields"]
