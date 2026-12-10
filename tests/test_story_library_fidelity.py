from taletoon.story_library.fidelity import evaluate_fidelity, is_production_eligible


def test_registered_source_requires_snapshot_and_approval_metadata() -> None:
    assert (
        is_production_eligible(
            "registered_edition",
            {"production_eligible": True, "approved": True, "source_snapshot_hash": ""},
        )
        is False
    )


def test_fidelity_blocks_frog_prince_friend_ending() -> None:
    result = evaluate_fidelity(
        {"canonical_ending": "王子恢复身份后与公主成婚", "forbidden_outcomes": ["成为朋友", "friends"]},
        {"full_synopsis": "公主和王子最后成为朋友。"},
    )

    assert result["production_eligible"] is False
    assert result["blockers"][0]["code"] == "fidelity.canonical_ending_changed"


def test_full_text_source_is_eligible_when_no_fact_rewrite() -> None:
    result = evaluate_fidelity(
        {"canonical_ending": "王子恢复身份后与公主成婚", "forbidden_outcomes": []},
        {"full_synopsis": "王子恢复身份后与公主成婚。"},
    )

    assert is_production_eligible("provided_full_text", result) is True
