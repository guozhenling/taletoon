from taletoon.picturebook.story_library import get_story_template, get_story_templates
from taletoon.picturebook.story_library.schemas import validate_story_blueprint


def test_builtin_story_catalog_has_three_complete_safe_skeletons():
    templates = get_story_templates()
    assert {item.story_id for item in templates} >= {
        "three_little_pigs",
        "little_red_riding_hood",
        "ugly_duckling",
    }
    for template in templates:
        assert validate_story_blueprint(template) == []
        beat_ids = [beat.beat_id for beat in template.required_beats]
        assert beat_ids[0] == "setup"
        assert "inciting_incident" in beat_ids
        assert "resolution" in beat_ids
        assert beat_ids[-1] == "review"


def test_story_blueprint_does_not_hardcode_age_range():
    template = get_story_template("three_little_pigs")
    assert not hasattr(template, "age_range")
    assert template.adaptation_policy
