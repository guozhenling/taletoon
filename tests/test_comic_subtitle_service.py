from __future__ import annotations

import pytest


def test_validate_english_track_blocks_merged_words() -> None:
    from taletoon.picturebook.comic_text_quality import validate_english_track

    with pytest.raises(ValueError, match="拼接"):
        validate_english_track("The night becomes morewondrous.")
