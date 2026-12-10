from __future__ import annotations

import pytest

from taletoon.picturebook.comic_subtitle_service import (
    DEFAULT_SUBTITLE_CONFIG,
    SubtitleQualityError,
    normalize_subtitle_config,
    split_narrative_segment,
    validate_narrative_repeats,
)


def test_normalize_subtitle_config_applies_safe_defaults() -> None:
    assert normalize_subtitle_config({}) == DEFAULT_SUBTITLE_CONFIG


def test_validate_narrative_repeats_blocks_unmarked_narration() -> None:
    segments = [
        {"segment_id": "s1", "subtitle_en": "The wolf comes.", "intentional_repeat": False},
        {"segment_id": "s2", "subtitle_en": "The wolf comes!", "intentional_repeat": False},
    ]

    with pytest.raises(SubtitleQualityError, match="s1.*s2"):
        validate_narrative_repeats(segments)


def test_validate_narrative_repeats_ignores_discourse_prefixes() -> None:
    segments = [
        {"segment_id": "s1", "subtitle_en": "First, The wolf comes.", "intentional_repeat": False},
        {"segment_id": "s2", "subtitle_en": "Then, The wolf comes!", "intentional_repeat": False},
    ]

    with pytest.raises(SubtitleQualityError, match="s1.*s2"):
        validate_narrative_repeats(segments)


def test_validate_english_track_blocks_merged_words() -> None:
    from taletoon.picturebook.comic_text_quality import validate_english_track

    with pytest.raises(ValueError, match="拼接"):
        validate_english_track("The night becomes morewondrous.")


def test_validate_narrative_repeats_allows_explicit_repetition() -> None:
    segments = [
        {"segment_id": "s1", "subtitle_en": "Run, run!", "intentional_repeat": True},
        {"segment_id": "s2", "subtitle_en": "Run, run!", "intentional_repeat": True},
    ]

    assert validate_narrative_repeats(segments) == [{"segment_id": "s2", "previous_segment_id": "s1", "text": "runrun"}]


def test_validate_narrative_repeats_blocks_mixed_intentional_flags() -> None:
    segments = [
        {"segment_id": "s1", "subtitle_en": "Run, run!", "intentional_repeat": False},
        {"segment_id": "s2", "subtitle_en": "Run, run!", "intentional_repeat": True},
    ]

    with pytest.raises(SubtitleQualityError, match="s1.*s2"):
        validate_narrative_repeats(segments)


def test_split_narrative_segment_keeps_source_and_limits_cues_to_two_lines() -> None:
    segment = {
        "segment_id": "s1",
        "subtitle_en": "The little rabbit walks through the forest and looks for a warm and safe home.",
        "subtitle_zh": "小兔子穿过森林，寻找一个温暖又安全的家。",
        "tts_text_en": "The little rabbit walks through the forest and looks for a warm and safe home.",
    }

    cues = split_narrative_segment(segment, width=720, height=1280, config={"subtitle_mode": "bilingual"})

    assert len(cues) > 1
    assert all(cue["source_segment_id"] == "s1" for cue in cues)
    assert all(cue["subtitle_en"].count("\n") < 2 for cue in cues)
    assert all(cue["subtitle_zh"].count("\n") < 2 for cue in cues)
    assert "".join(cue["subtitle_en"] for cue in cues).replace(" ", "") in segment["subtitle_en"].replace(" ", "")


def test_split_narrative_segment_does_not_create_empty_bilingual_cues() -> None:
    cues = split_narrative_segment(
        {
            "segment_id": "s1",
            "subtitle_en": "He enters the palace respectfully, meets the Princess of Bengal, and receives her protection and hospitality.",
            "subtitle_zh": "他彬彬有礼地走进宫殿，见到了孟加拉公主，并得到了她的保护和热情招待。",
            "tts_text_en": "He enters the palace respectfully, meets the Princess of Bengal, and receives her protection and hospitality.",
        },
        width=1080,
        height=1920,
        config={"subtitle_mode": "bilingual"},
    )

    assert cues
    assert all(cue["subtitle_en"].strip() for cue in cues)
    assert all(cue["subtitle_zh"].strip() for cue in cues)
    assert all(cue["tts_text_en"].strip() for cue in cues)
    assert "".join(cue["subtitle_en"] for cue in cues).replace(" ", "") == (
        "Heentersthepalacerespectfully,meetsthePrincessofBengal,andreceivesherprotectionandhospitality."
    )


def test_split_narrative_segment_keeps_terminal_punctuation_with_chinese_text() -> None:
    cues = split_narrative_segment(
        {
            "segment_id": "s1",
            "subtitle_en": "Over two months the prince and princess fall in love, and he decides to return to Persia to seek marriage properly.",
            "subtitle_zh": "两个多月里，王子和公主相爱了，他决定回到波斯，按合适的礼节请求成婚。",
            "tts_text_en": "Over two months the prince and princess fall in love, and he decides to return to Persia to seek marriage properly.",
        },
        width=1080,
        height=1920,
        config={"subtitle_mode": "bilingual"},
    )

    assert all(any("\u3400" <= char <= "\u9fff" for char in cue["subtitle_zh"]) for cue in cues)
    assert cues[-1]["subtitle_zh"].endswith("。")
