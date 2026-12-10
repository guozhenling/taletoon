from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

IMAGE_AUDIT_PENDING = "pending"
IMAGE_AUDIT_PASSED = "passed"
IMAGE_AUDIT_FAILED = "failed"
RAW_IMAGE_ASSET = "raw_image"
RENDERED_IMAGE_ASSET = "image"


class ProjectStatus(str, Enum):
    DRAFT = "draft"
    PLANNED = "planned"
    IMAGES_READY = "images_ready"
    AUDIO_READY = "audio_ready"
    VIDEO_READY = "video_ready"
    FAILED = "failed"
    ARCHIVED = "archived"


class PageStatus(str, Enum):
    PLANNED = "planned"
    IMAGE_READY = "image_ready"
    AUDIO_READY = "audio_ready"
    VIDEO_READY = "video_ready"
    FAILED = "failed"


class AssetType(str, Enum):
    RAW_IMAGE = RAW_IMAGE_ASSET
    IMAGE = RENDERED_IMAGE_ASSET
    IMAGE_WITH_TEXT = "image_with_text"
    AUDIO = "audio"
    SUBTITLE = "subtitle"
    VIDEO = "video"
    MANIFEST = "manifest"
    REPORT = "report"
    ZIP = "zip"


class SourceType(str, Enum):
    MANUAL = "manual"
    LOCAL_VIDEO = "local_video"
    VIDEO_ASSET = "video_asset"
    CONTENT_DECISION = "content_decision"


AspectRatio = Literal["9:16", "1:1", "16:9"]
GenerationMode = Literal["legacy", "story_narrative_v1", "simple_theme_v1"]


class PicturebookGenerationRequest(BaseModel):
    generation_mode: GenerationMode = "legacy"
    source_local_video_run_ids: list[str] = Field(default_factory=list)
    primary_source_local_video_run_id: str | None = None
    topic_name: str = ""
    topic_brief: str = ""
    primary_learning_word: str = ""
    target_vocabulary: list[str] = Field(default_factory=list)
    target_duration_seconds: int | None = Field(default=None, ge=15, le=90)
    subtitle_style: dict[str, Any] | None = None
    story_template_id: str | None = None
    custom_story_brief: str | None = None
    learning_pattern: str | None = None
    learning_vocabulary: list[str] = Field(default_factory=list)

    @field_validator(
        "primary_source_local_video_run_id",
        "topic_name",
        "topic_brief",
        "primary_learning_word",
    )
    @classmethod
    def strip_optional_string(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("source_local_video_run_ids")
    @classmethod
    def clean_source_local_video_run_ids(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values if value and value.strip()]
        if len(cleaned) > 5:
            raise ValueError("最多只能选择 5 个报告")
        return cleaned

    @field_validator("target_vocabulary")
    @classmethod
    def clean_target_vocabulary(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value and value.strip()]

    @field_validator("learning_vocabulary")
    @classmethod
    def clean_learning_vocabulary(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value and value.strip()][:3]

    @model_validator(mode="after")
    def validate_generation_contract(self) -> PicturebookGenerationRequest:
        legacy_source_id = getattr(self, "source_local_video_run_id", None)
        if legacy_source_id and not self.source_local_video_run_ids:
            self.source_local_video_run_ids = [legacy_source_id.strip()]
        if legacy_source_id and self.source_local_video_run_ids and self.primary_source_local_video_run_id is None:
            self.primary_source_local_video_run_id = legacy_source_id.strip()
        if (
            self.primary_source_local_video_run_id is not None
            and self.source_local_video_run_ids
            and self.primary_source_local_video_run_id not in self.source_local_video_run_ids
        ):
            raise ValueError("primary_source_local_video_run_id 必须属于 source_local_video_run_ids")
        if self.generation_mode == "simple_theme_v1":
            has_learning_word = bool(self.primary_learning_word)
            has_vocabulary = bool(self.target_vocabulary)
            if not has_learning_word and not has_vocabulary:
                raise ValueError("simple_theme_v1 需要 primary_learning_word 或 target_vocabulary")
            all_words = [self.primary_learning_word, *self.target_vocabulary]
            unique_words = {word.strip().lower() for word in all_words if word.strip()}
            if len(unique_words) > 6:
                raise ValueError("simple_theme_v1 最多支持 6 个目标词")
        return self


class PicturebookCreateRequest(PicturebookGenerationRequest):
    title: str = "幼儿英语绘本短视频"
    target_word: str
    target_word_cn: str = ""
    age_range: str = "3-5"
    template_id: str = "object_intro_4_shots"
    source_type: SourceType = SourceType.MANUAL
    source_ref_id: str | None = None
    aspect_ratio: AspectRatio = "9:16"
    page_count: int = Field(default=4, ge=3, le=20)

    @model_validator(mode="after")
    def validate_page_count_for_mode(self) -> PicturebookCreateRequest:
        if self.generation_mode == "story_narrative_v1":
            if self.page_count not in {4} and not 7 <= self.page_count <= 20:
                raise ValueError("story_narrative_v1 的 page_count 必须为 7-20")
        elif self.page_count > 8:
            raise ValueError("旧版和 simple_theme_v1 的 page_count 不能超过 8")
        return self

    @field_validator("title", "target_word", "age_range", "template_id")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空")
        return cleaned

    @field_validator("target_word_cn")
    @classmethod
    def strip_optional(cls, value: str) -> str:
        return value.strip()


class PicturebookUpdateRequest(BaseModel):
    title: str | None = None
    target_word: str | None = None
    target_word_cn: str | None = None
    age_range: str | None = None
    aspect_ratio: AspectRatio | None = None
    character_bible: dict[str, Any] | None = None
    style_bible: dict[str, Any] | None = None
    safety_rules: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None


class PicturebookPlanRequest(PicturebookGenerationRequest):
    target_word: str
    target_word_cn: str = ""
    age_range: str = "3-5"
    template_id: str = "object_intro_4_shots"
    page_count: int = Field(default=4, ge=3, le=20)
    source_local_video_run_id: str | None = None

    @field_validator("target_word")
    @classmethod
    def strip_target_word(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("target_word 不能为空")
        return cleaned

    @model_validator(mode="after")
    def validate_page_count_for_mode(self) -> PicturebookPlanRequest:
        if self.generation_mode == "story_narrative_v1":
            if self.page_count not in {4} and not 7 <= self.page_count <= 20:
                raise ValueError("story_narrative_v1 的 page_count 必须为 7-20")
        elif self.page_count > 8:
            raise ValueError("旧版和 simple_theme_v1 的 page_count 不能超过 8")
        return self


class PicturebookPageDraft(BaseModel):
    page_no: int
    time_range: str
    learning_goal: str
    english_sentence: str
    chinese_gloss: str = ""
    tts_text: str
    visual_prompt: str
    camera_prompt: str = ""
    action_prompt: str = ""
    negative_prompt: str = ""
    subtitle_position: str = "bottom"
    data: dict[str, Any] = Field(default_factory=dict)


class PicturebookPlan(BaseModel):
    character_bible: dict[str, Any]
    style_bible: dict[str, Any]
    safety_rules: dict[str, Any]
    pages: list[PicturebookPageDraft]
    bgm_prompt: str
    voice_prompt: str
    negative_prompt: str


class PicturebookPageUpdateRequest(BaseModel):
    english_sentence: str | None = None
    chinese_gloss: str | None = None
    tts_text: str | None = None
    visual_prompt: str | None = None
    camera_prompt: str | None = None
    action_prompt: str | None = None
    negative_prompt: str | None = None
    subtitle_position: str | None = None


class ImageGenerationSummary(BaseModel):
    project_id: str
    generated: int = 0
    skipped: int = 0
    failed: int = 0
    asset_ids: list[str] = Field(default_factory=list)
    failed_pages: list[int] = Field(default_factory=list)


class TtsGenerationSummary(ImageGenerationSummary):
    voice: str = "alloy"


class VideoComposeSummary(BaseModel):
    project_id: str
    video_path: str
    subtitle_path: str
    report_path: str | None = None
    asset_bundle_path: str | None = None
    duration_ms: int
    asset_ids: list[str] = Field(default_factory=list)


class AudioBytesResult(BaseModel):
    audio_bytes: bytes
    duration_ms: int
    mime_type: str = "audio/mpeg"
    extension: str = ".mp3"


class StoredPath(BaseModel):
    path: Path
    relative_path: str
