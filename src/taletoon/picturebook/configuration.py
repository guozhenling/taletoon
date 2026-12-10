from __future__ import annotations

from dataclasses import dataclass
from typing import Any

COMMON_FIELDS = frozenset(
    {
        "generation_mode",
        "title",
        "target_word",
        "target_word_cn",
        "age_range",
        "template_id",
        "page_count",
        "aspect_ratio",
        "subtitle_style",
        "source_local_video_run_ids",
        "primary_source_local_video_run_id",
        "source_local_video_run_id",
        "source_type",
        "source_ref_id",
    }
)


@dataclass(frozen=True)
class PicturebookModeConfig:
    mode: str
    title: str
    required_fields: frozenset[str]
    optional_fields: frozenset[str]
    required_any_of: tuple[frozenset[str], ...]
    allowed_template_ids: frozenset[str]
    # Fields explicitly forbidden for this mode (subtracted from COMMON_FIELDS so a
    # mode like fairy_tale_comic_v2 cannot accept teaching/limit fields).
    forbidden_fields: frozenset[str] = frozenset()

    @property
    def allowed_fields(self) -> frozenset[str]:
        return (COMMON_FIELDS | self.required_fields | self.optional_fields) - self.forbidden_fields


_MODE_CONFIGS = {
    "fairy_tale_comic_v2": PicturebookModeConfig(
        mode="fairy_tale_comic_v2",
        title="童话漫画短片",
        required_fields=frozenset({"source_id"}),
        optional_fields=frozenset(
            {"narration_language", "pacing_preference", "character_visual_direction", "reference_report_id"}
        ),
        required_any_of=(),
        allowed_template_ids=frozenset(),
        forbidden_fields=frozenset(
            {
                "target_word",
                "target_word_cn",
                "page_count",
                "target_duration_seconds",
                "learning_pattern",
                "learning_vocabulary",
                "primary_learning_word",
                "target_vocabulary",
            }
        ),
    ),
    "story_narrative_v1": PicturebookModeConfig(
        mode="story_narrative_v1",
        title="连续故事",
        required_fields=frozenset({"topic_brief"}),
        optional_fields=frozenset(
            {
                "topic_name",
                "primary_learning_word",
                "target_vocabulary",
                "target_duration_seconds",
                "story_template_id",
                "custom_story_brief",
                "learning_pattern",
                "learning_vocabulary",
            }
        ),
        required_any_of=(),
        allowed_template_ids=frozenset({"story_narrative_v1"}),
    ),
    "simple_theme_v1": PicturebookModeConfig(
        mode="simple_theme_v1",
        title="简单主题",
        required_fields=frozenset(),
        optional_fields=frozenset(
            {"topic_name", "topic_brief", "primary_learning_word", "target_vocabulary", "target_duration_seconds"}
        ),
        required_any_of=(frozenset({"primary_learning_word", "target_vocabulary"}),),
        allowed_template_ids=frozenset({"simple_theme_v1", "crayon_object_learning_v1", "object_intro_4_shots"}),
    ),
    "legacy": PicturebookModeConfig(
        mode="legacy",
        title="旧版单词卡",
        required_fields=frozenset(),
        optional_fields=frozenset(),
        required_any_of=(),
        allowed_template_ids=frozenset({"object_intro_4_shots", "crayon_object_learning_v1"}),
    ),
}


_MODE_DISPLAY_CONFIGS: dict[str, dict[str, Any]] = {
    "story_narrative_v1": {
        "display_name": "连续故事",
        "description": "用一个完整故事讲清角色、冲突和结局。",
        "core_fields": ("title", "age_range", "topic_brief", "template_id"),
        "advanced_fields": (
            "topic_name",
            "story_template_id",
            "primary_learning_word",
            "target_vocabulary",
            "learning_pattern",
            "learning_vocabulary",
            "target_duration_seconds",
            "subtitle_style",
            "source_local_video_run_ids",
            "primary_source_local_video_run_id",
        ),
        "default_page_count": 8,
    },
    "simple_theme_v1": {
        "display_name": "简单主题",
        "description": "围绕一个词或生活主题，快速制作认知与跟读内容。",
        "core_fields": (
            "title",
            "target_word",
            "target_word_cn",
            "age_range",
            "page_count",
            "template_id",
            "primary_learning_word",
            "target_vocabulary",
        ),
        "advanced_fields": (
            "topic_name",
            "target_duration_seconds",
            "subtitle_style",
            "source_local_video_run_ids",
            "primary_source_local_video_run_id",
        ),
        "default_page_count": 5,
    },
    "legacy": {
        "display_name": "旧版单词卡",
        "description": "保留原有单词卡流程，用于快速回归和对象介绍。",
        "core_fields": ("title", "target_word", "target_word_cn", "age_range", "page_count", "template_id"),
        "advanced_fields": ("subtitle_style",),
        "default_page_count": 4,
    },
}


def get_mode_config(mode: str) -> PicturebookModeConfig:
    try:
        return _MODE_CONFIGS[mode]
    except KeyError as exc:
        raise ValueError(f"不支持的绘本模式: {mode}") from exc


def get_mode_display_config(mode: str) -> dict[str, Any]:
    """Return UI metadata derived from the same mode contract as validation."""
    config = get_mode_config(mode)
    try:
        display = _MODE_DISPLAY_CONFIGS[mode]
    except KeyError as exc:
        raise ValueError(f"不支持的绘本展示模式: {mode}") from exc
    return {
        **display,
        "mode": mode,
        "allowed_fields": tuple(sorted(config.allowed_fields)),
        "allowed_template_ids": tuple(sorted(config.allowed_template_ids)),
    }


def validate_mode_payload(mode: str, payload: dict[str, Any], *, strict_required: bool = True) -> dict[str, Any]:
    config = get_mode_config(mode)
    normalized = dict(payload)
    normalized["generation_mode"] = mode
    if strict_required:
        for field in config.required_fields:
            if not str(normalized.get(field) or "").strip():
                raise ValueError(f"{config.title}需要填写 {field}")
    for alternatives in config.required_any_of:
        if not any(normalized.get(field) for field in alternatives):
            raise ValueError(f"{config.title}至少需要填写 {' 或 '.join(sorted(alternatives))}")
    irrelevant = sorted(
        field
        for field, value in normalized.items()
        if field not in config.allowed_fields and value not in (None, "", [], {})
    )
    if irrelevant:
        raise ValueError(f"{config.title}不支持字段: {', '.join(irrelevant)}")
    template_id = normalized.get("template_id")
    if template_id and template_id not in config.allowed_template_ids:
        raise ValueError(f"{config.title}不支持画面模板: {template_id}")
    return normalized


__all__ = ["PicturebookModeConfig", "get_mode_config", "get_mode_display_config", "validate_mode_payload"]
