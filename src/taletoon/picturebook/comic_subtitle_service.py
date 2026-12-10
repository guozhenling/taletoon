"""Pure subtitle and narration-segmentation rules for fairy-tale comic videos."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import re
from typing import Any

DEFAULT_SUBTITLE_CONFIG: dict[str, Any] = {
    "config_version": "comic_subtitle_v1",
    "subtitle_mode": "bilingual",
    "subtitle_style": "movie_bottom",
    "subtitle_position": "bottom_safe",
    "subtitle_font_size": "medium",
    "subtitle_custom_font_size": None,
    "subtitle_safe_margin": None,
}

SUBTITLE_MODES = {"zh_only", "en_only", "bilingual"}
SUBTITLE_STYLES = {"movie_bottom", "storybook_safe", "comic_bubble"}
SUBTITLE_POSITIONS = {"bottom_safe", "top_safe", "center", "comic_bubble"}
SUBTITLE_FONT_SIZES = {"small", "medium", "large", "custom"}


class SubtitleQualityError(ValueError):
    """A blocking subtitle/story quality error."""


def normalize_subtitle_config(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge a user config with safe defaults and validate enum values."""
    result = deepcopy(DEFAULT_SUBTITLE_CONFIG)
    result.update({key: value for key, value in (config or {}).items() if value is not None})
    for key, choices, label in (
        ("subtitle_mode", SUBTITLE_MODES, "字幕语言"),
        ("subtitle_style", SUBTITLE_STYLES, "字幕样式"),
        ("subtitle_position", SUBTITLE_POSITIONS, "字幕位置"),
        ("subtitle_font_size", SUBTITLE_FONT_SIZES, "字幕字号"),
    ):
        if result[key] not in choices:
            raise SubtitleQualityError(f"{label}不支持：{result[key]}")
    if result["subtitle_font_size"] == "custom":
        size = result.get("subtitle_custom_font_size")
        if not isinstance(size, (int, float)) or not 18 <= size <= 120:
            raise SubtitleQualityError("自定义字幕字号必须在 18 到 120 之间")
    else:
        result["subtitle_custom_font_size"] = None
    return result


_DISCOURSE_PREFIX_RE = re.compile(
    r"^(?:(?:first|then|after\s+that|next|finally)\s*,?\s*)+",
    flags=re.IGNORECASE,
)


def normalize_story_text(value: str) -> str:
    """Normalize generated story text for duplicate detection without changing output."""
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
    cleaned = _DISCOURSE_PREFIX_RE.sub("", cleaned)
    return re.sub(r"[\s\W_]+", "", cleaned.casefold(), flags=re.UNICODE)


def validate_narrative_repeats(segments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return intentional repeats and block unmarked duplicate narration."""
    seen: dict[str, tuple[str, bool]] = {}
    intentional: list[dict[str, Any]] = []
    for segment in segments:
        text = normalize_story_text(str(segment.get("subtitle_en") or segment.get("tts_text_en") or ""))
        if not text:
            continue
        segment_id = str(segment.get("segment_id") or "")
        previous = seen.get(text)
        previous_id = previous[0] if previous else None
        current_intentional = bool(segment.get("intentional_repeat", False))
        if previous and not (previous[1] and current_intentional):
            raise SubtitleQualityError(f"普通叙述重复：{previous_id} 与 {segment_id}")
        if previous_id:
            intentional.append({"segment_id": segment_id, "previous_segment_id": previous_id, "text": text})
        else:
            seen[text] = (segment_id, current_intentional)
    return intentional


def _chunk_english(text: str, max_words: int = 9) -> list[str]:
    words = text.replace("\n", " ").split()
    return [" ".join(words[index : index + max_words]) for index in range(0, len(words), max_words)] or [""]


def _chunk_chinese(text: str, max_chars: int = 18) -> list[str]:
    compact = re.sub(r"\s+", "", text.replace("\n", ""))
    chunks: list[str] = []
    while compact:
        boundary = min(max_chars, len(compact))
        punctuation = max((compact.rfind(mark, 0, boundary) for mark in "，。！？；"), default=-1)
        if punctuation >= max_chars // 2:
            boundary = punctuation + 1
        chunks.append(compact[:boundary])
        compact = compact[boundary:]
    # Keep sentence punctuation attached to a Chinese-text cue. A punctuation-
    # only cue cannot satisfy bilingual subtitle validation.
    for index in range(len(chunks) - 1, 0, -1):
        if not re.search(r"[\u3400-\u9fff]", chunks[index]):
            chunks[index - 1] += chunks.pop(index)
    return chunks or [""]


def _merge_chunks(chunks: list[str], target_count: int) -> list[str]:
    """Merge adjacent chunks without dropping text or creating empty cues."""
    if target_count <= 0:
        return [""]
    if len(chunks) <= target_count:
        return chunks or [""]
    result: list[str] = []
    start = 0
    for index in range(target_count):
        remaining_chunks = len(chunks) - start
        remaining_slots = target_count - index
        take = max(1, (remaining_chunks + remaining_slots - 1) // remaining_slots)
        result.append("".join(chunks[start : start + take]))
        start += take
    return result


def split_narrative_segment(
    segment: Mapping[str, Any], *, width: int, height: int, config: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Split one narrative segment into ordered subtitle/TTS cues.

    Width and height are accepted so the caller can later tune limits by canvas
    size; the initial deterministic policy uses readable language-unit limits.
    """
    del width, height
    normalized = normalize_subtitle_config(config)
    english = str(segment.get("subtitle_en") or "").strip()
    chinese = str(segment.get("subtitle_zh") or "").strip()
    tts = str(segment.get("tts_text_en") or english).strip()
    english_chunks = _chunk_english(english)
    chinese_chunks = _chunk_chinese(chinese)
    # Pair every cue with both language tracks. The longer track is merged
    # rather than creating an empty subtitle and repeating the full TTS text.
    count = min(len(english_chunks), len(chinese_chunks))
    english_chunks = _merge_chunks(english_chunks, count)
    chinese_chunks = _merge_chunks(chinese_chunks, count)
    source_id = str(segment.get("source_segment_id") or segment.get("segment_id") or "")
    cues: list[dict[str, Any]] = []
    for index in range(count):
        cue_en = english_chunks[index] if index < len(english_chunks) else ""
        cue_zh = chinese_chunks[index] if index < len(chinese_chunks) else ""
        cues.append(
            {
                "cue_id": f"{source_id}-{index + 1}",
                "segment_id": str(segment.get("segment_id") or source_id),
                "source_segment_id": source_id,
                "cue_no": index + 1,
                "subtitle_en": cue_en if normalized["subtitle_mode"] != "zh_only" else "",
                "subtitle_zh": cue_zh if normalized["subtitle_mode"] != "en_only" else "",
                "tts_text_en": cue_en or tts,
                "intentional_repeat": bool(segment.get("intentional_repeat", False)),
            }
        )
    return cues
