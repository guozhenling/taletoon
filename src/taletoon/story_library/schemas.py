from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class StoryType(str, Enum):
    PUBLIC_DOMAIN = "public_domain"
    ORIGINAL = "original"


class StoryLibraryStatus(str, Enum):
    DRAFT = "draft"
    REVIEW_READY = "review_ready"
    APPROVED = "approved"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class ContentInputMode(str, Enum):
    SUMMARY_ONLY = "summary_only"
    PASTED_TEXT = "pasted_text"
    UPLOADED_DOCUMENT = "uploaded_document"


class SourceMode(str, Enum):
    LEGACY_SUMMARY_ONLY = "legacy_summary_only"
    REGISTERED_EDITION = "registered_edition"
    PROVIDED_FULL_TEXT = "provided_full_text"
    AUTHOR_FULL_TEXT = "author_full_text"
    AUTHOR_FACT_CARD = "author_fact_card"


class StoryLibraryCreateRequest(BaseModel):
    story_type: StoryType
    title_zh: str = Field(min_length=1, max_length=255)
    summary: str = Field(min_length=1)
    author_or_source: str = ""
    source_url: str = ""
    title_en: str = ""
    aliases: list[str] = Field(default_factory=list)
    full_text: str = ""
    source_mode: SourceMode = SourceMode.LEGACY_SUMMARY_ONLY
    source_edition_id: str = ""
    source_edition_note: str = ""
    author_fact_card: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _original_defaults_author(self) -> StoryLibraryCreateRequest:
        self.title_zh = self.title_zh.strip()
        self.summary = self.summary.strip()
        self.author_or_source = self.author_or_source.strip() or ("我" if self.story_type is StoryType.ORIGINAL else "")
        self.full_text = self.full_text.strip()
        if self.source_mode is SourceMode.REGISTERED_EDITION and not self.source_edition_id.strip():
            raise ValueError("请选择系统规范来源版本")
        # A provided public-domain text may be uploaded immediately after draft
        # creation. Review/approval enforces that the document is present before
        # the record becomes production-eligible.
        if self.source_mode is SourceMode.AUTHOR_FULL_TEXT and not self.full_text:
            raise ValueError("该来源模式必须提供完整原文")
        if self.source_mode is SourceMode.AUTHOR_FACT_CARD:
            required = {"characters", "opening", "goal", "conflict", "turning_point", "ending", "theme"}
            missing = sorted(required - set(self.author_fact_card))
            if missing:
                raise ValueError(f"作者事实卡缺少字段: {', '.join(missing)}")
        return self


class StoryLibraryUpdateRequest(BaseModel):
    summary: str = Field(min_length=1)
    author_or_source: str = ""
    source_url: str = ""
    title_en: str = ""
    aliases: list[str] = Field(default_factory=list)
    full_text: str = ""
    edit_reason: str = ""
    document_id: str | None = None

    @model_validator(mode="after")
    def _single_original_input(self) -> StoryLibraryUpdateRequest:
        if self.full_text.strip() and self.document_id:
            raise ValueError("粘贴原文和上传文档必须二选一")
        return self


class DeletionRequest(BaseModel):
    confirm_title: str = Field(min_length=1, max_length=255)


class RejectionRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _strip_reason(self) -> RejectionRequest:
        self.reason = self.reason.strip()
        if not self.reason:
            raise ValueError("请填写驳回原因")
        return self


class ReviewPayload(BaseModel):
    risk_level: str
    risk_findings: list[Any] = Field(default_factory=list)
    source_check: dict[str, Any] = Field(default_factory=dict)
    completeness_check: dict[str, Any] = Field(default_factory=dict)
    blocking_issues: list[Any] = Field(default_factory=list)
    characters: list[dict[str, Any]] = Field(default_factory=list)
    required_beats: list[dict[str, Any]] = Field(default_factory=list)
    story_map: list[dict[str, Any]] = Field(default_factory=list)
    episode_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    text_storyboard: list[dict[str, Any]] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)

    @field_validator("story_map", mode="before")
    @classmethod
    def _normalize_keyed_story_map(cls, value: Any) -> Any:
        """Accept provider stage maps while persisting the list contract used by production."""
        if not isinstance(value, dict):
            return value
        nodes: list[dict[str, Any]] = []
        for order, (beat_id, raw_node) in enumerate(value.items(), start=1):
            node = dict(raw_node) if isinstance(raw_node, dict) else {"summary": str(raw_node)}
            node.setdefault("beat_id", beat_id)
            node.setdefault("order", order)
            nodes.append(node)
        return nodes

    @model_validator(mode="after")
    def _required_planning_sections(self) -> ReviewPayload:
        if self.risk_level not in {"low", "medium", "high"}:
            raise ValueError("risk_level 必须是 low、medium 或 high")
        return self


class SeriesVisualVersionRequest(BaseModel):
    """Request to move an incomplete series chapter to a visual version."""

    visual_version_id: str = Field(min_length=1, max_length=64)

    @field_validator("visual_version_id")
    @classmethod
    def _strip_visual_version_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("visual_version_id 不能为空")
        return value
