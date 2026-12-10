from __future__ import annotations

import pytest

from taletoon.picturebook.fairy_tale_catalog import (
    get_fairy_tale_source,
    list_fairy_tale_sources,
)
from taletoon.picturebook.fairy_tale_models import StorySourceReviewStatus


def test_three_little_pigs_source_is_reviewed_and_active() -> None:
    source = get_fairy_tale_source("three_little_pigs")
    assert source.public_domain_review_status is StorySourceReviewStatus.REVIEWED
    assert source.active is True
    assert source.source_beats
    assert source.review_notes
    assert source.forbidden_reference_notes


def test_three_little_pigs_has_complete_causal_story_contract() -> None:
    source = get_fairy_tale_source("three_little_pigs")
    beat_ids = [beat.beat_id for beat in source.source_beats]
    assert beat_ids == [
        "leave_home",
        "straw_choice",
        "wood_choice",
        "brick_choice",
        "quick_houses_done",
        "play_and_taunt",
        "brick_house_done",
        "wolf_motive",
        "straw_house_falls",
        "wood_house_falls",
        "brick_house_holds",
        "change_and_build_together",
        "warm_ending",
    ]
    assert source.source_version == "three_little_pigs-v3"
    assert source.story_contract["theme"] == "认真做事带来安全与成长"
    assert "教室" in source.visual_policy["forbidden_locations"]


def test_unknown_source_raises() -> None:
    with pytest.raises(ValueError, match="未知童话来源"):
        get_fairy_tale_source("does_not_exist")


def test_list_sources_only_returns_active_and_reviewed() -> None:
    sources = list_fairy_tale_sources()
    assert all(item.active for item in sources)
    assert {item.public_domain_review_status for item in sources} == {StorySourceReviewStatus.REVIEWED}
    assert any(item.story_key == "three_little_pigs" for item in sources)
    assert any(item.source_family == "一千零一夜" for item in sources)


def test_catalog_does_not_embed_modern_translations() -> None:
    source = get_fairy_tale_source("three_little_pigs")
    # Catalog stores only abstract plot beats and adaptation rules, never modern
    # translations or visual expressions.
    for beat in source.source_beats:
        assert "影视" not in beat.summary
        assert "插画" not in beat.summary
