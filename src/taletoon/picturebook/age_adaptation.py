from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgeAdaptationPolicy:
    age_range: str
    max_sentence_words: int
    narration_ratio: str
    conflict_style: str
    page_density: str


_POLICIES = {
    "3-5": AgeAdaptationPolicy("3-5", 8, "mostly narration", "gentle obstacle and safe choice", "one action per page"),
    "5-7": AgeAdaptationPolicy(
        "5-7",
        11,
        "balanced narration and dialogue",
        "clear consequence without danger detail",
        "one action plus one reaction",
    ),
    "7-9": AgeAdaptationPolicy(
        "7-9", 16, "more dialogue", "cause and effect with mild suspense", "one action, reaction, and reflection"
    ),
}


def resolve_age_adaptation(age_range: str) -> AgeAdaptationPolicy:
    cleaned = (age_range or "").strip()
    if cleaned not in _POLICIES:
        supported = ", ".join(_POLICIES)
        raise ValueError(f"不支持的 age_range: {cleaned}; 支持值: {supported}")
    return _POLICIES[cleaned]
