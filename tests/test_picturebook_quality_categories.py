from taletoon.picturebook.quality import build_quality_categories


def test_quality_categories_split_story_issues_by_domain():
    report = {
        "story_issues": [{"code": "story.missing_required_beat", "severity": "error", "page_no": 0}],
        "continuity_issues": [{"code": "continuity.character_drift", "severity": "warning", "page_no": 2}],
        "script_issues": [{"code": "quality.age_sentence_too_long", "severity": "warning", "page_no": 3}],
        "prompt_issues": [{"code": "quality.missing_prompt_person_consistency", "severity": "error", "page_no": 4}],
    }
    categories = build_quality_categories(report)
    assert categories["story_structure_issues"][0]["code"] == "story.missing_required_beat"
    assert categories["character_issues"][0]["code"] == "continuity.character_drift"
    assert categories["age_adaptation_issues"][0]["code"] == "quality.age_sentence_too_long"
    assert categories["learning_alignment_issues"] == []
