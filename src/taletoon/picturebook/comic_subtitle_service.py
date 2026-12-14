"""Pure subtitle and narration-segmentation rules for fairy-tale comic videos."""

from __future__ import annotations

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


_DISCOURSE_PREFIX_RE = re.compile(
    r"^(?:(?:first|then|after\s+that|next|finally)\s*,?\s*)+",
    flags=re.IGNORECASE,
)


def normalize_story_text(value: str) -> str:
    """Normalize generated story text for duplicate detection without changing output."""
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
    cleaned = _DISCOURSE_PREFIX_RE.sub("", cleaned)
    return re.sub(r"[\s\W_]+", "", cleaned.casefold(), flags=re.UNICODE)
