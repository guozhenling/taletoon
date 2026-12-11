from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
import hashlib
import json
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    computed_field,
    field_validator,
    model_validator,
)

_SUPPORTED_LANGUAGES = {"en", "zh"}
_SUBTITLE_MODES = {"zh_only", "en_only", "bilingual"}
_SUBTITLE_STYLES = {"movie_bottom", "storybook_safe", "comic_bubble"}
_SUBTITLE_POSITIONS = {"bottom_safe", "top_safe", "center", "comic_bubble"}
_SUBTITLE_FONT_SIZES = {"small", "medium", "large", "custom"}
_VOICE_REDACTED_KEYS = {
    "api_key",
    "api_key_source",
    "access_token",
    "base_url",
    "has_api_key",
    "kind",
    "secret",
    "token",
}
_DEFAULT_VOICE_PROVIDER = "configured_provider"
_DEFAULT_VOICE_MODEL = "configured_model"
_PAGE_TURN_PRESET_DURATIONS_MS = {
    "gentle_book": 600,
    "standard_book": 400,
    "brisk_book": 250,
}
_DELIVERY_VARIANT_STATUSES = {
    "draft",
    "planning",
    "ready",
    "running",
    "paused",
    "failed",
    "succeeded",
    "cancelled",
}


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ProductionJobStatus(str, Enum):
    queued = "queued"
    running = "running"
    paused = "paused"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ProductionJobStatus.succeeded,
            ProductionJobStatus.failed,
            ProductionJobStatus.cancelled,
        }

    def can_transition_to(self, next_status: ProductionJobStatus) -> bool:
        if next_status == self:
            return True
        return next_status in _JOB_STATUS_TRANSITIONS[self]


class ProductionNodeStatus(str, Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    retryable_failed = "retryable_failed"
    blocked = "blocked"
    cancelled = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ProductionNodeStatus.succeeded,
            ProductionNodeStatus.cancelled,
        }

    @property
    def is_retryable(self) -> bool:
        return self in {
            ProductionNodeStatus.retryable_failed,
            ProductionNodeStatus.blocked,
        }

    def can_transition_to(self, next_status: ProductionNodeStatus) -> bool:
        if next_status == self:
            return True
        return next_status in _NODE_STATUS_TRANSITIONS[self]


_JOB_STATUS_TRANSITIONS = {
    ProductionJobStatus.queued: frozenset({ProductionJobStatus.running, ProductionJobStatus.cancelled}),
    ProductionJobStatus.running: frozenset(
        {
            ProductionJobStatus.paused,
            ProductionJobStatus.succeeded,
            ProductionJobStatus.failed,
            ProductionJobStatus.cancelled,
        }
    ),
    ProductionJobStatus.paused: frozenset({ProductionJobStatus.running, ProductionJobStatus.cancelled}),
    ProductionJobStatus.succeeded: frozenset(),
    ProductionJobStatus.failed: frozenset(),
    ProductionJobStatus.cancelled: frozenset(),
}

_NODE_STATUS_TRANSITIONS = {
    ProductionNodeStatus.pending: frozenset({ProductionNodeStatus.running, ProductionNodeStatus.cancelled}),
    ProductionNodeStatus.running: frozenset(
        {
            ProductionNodeStatus.succeeded,
            ProductionNodeStatus.retryable_failed,
            ProductionNodeStatus.blocked,
            ProductionNodeStatus.cancelled,
        }
    ),
    ProductionNodeStatus.retryable_failed: frozenset(
        {
            ProductionNodeStatus.pending,
            ProductionNodeStatus.running,
            ProductionNodeStatus.cancelled,
        }
    ),
    ProductionNodeStatus.blocked: frozenset(
        {
            ProductionNodeStatus.pending,
            ProductionNodeStatus.running,
            ProductionNodeStatus.cancelled,
        }
    ),
    ProductionNodeStatus.succeeded: frozenset(),
    ProductionNodeStatus.cancelled: frozenset(),
}


class DeliveryVariant(_FrozenModel):
    delivery_variant_id: str | None = None
    project_id: str | None = None
    base_variant_id: str | None = None
    language: str = "en"
    status: str = "draft"
    script_version: int = Field(default=1, ge=1)
    config_snapshot: ProductionConfigSnapshot = Field(default_factory=lambda: normalize_delivery_config("en", {}))
    asset_reuse_policy: dict[str, Any] = Field(default_factory=dict)
    output_manifest: dict[str, Any] = Field(default_factory=dict)
    error_payload: dict[str, Any] | None = None

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        return _normalize_language(value)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in _DELIVERY_VARIANT_STATUSES:
            raise ValueError("不支持的交付版本状态")
        return value

    @computed_field(return_type=str)
    def config_hash(self) -> str:
        return self.config_snapshot.config_hash


class LocalizedSegment(_FrozenModel):
    segment_id: str
    delivery_variant_id: str
    page_id: str
    source_segment_id: str | None = None
    language: str = "en"
    text: str
    subtitle_text: str
    sequence_no: int = Field(ge=1)
    duration_ms: int | None = Field(default=None, ge=0)
    audio_asset_id: str | None = None
    status: str = "draft"
    error_payload: dict[str, Any] | None = None

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        return _normalize_language(value)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if not value:
            raise ValueError("status 不能为空")
        return value


class ProductionNode(_FrozenModel):
    node_key: str = Field(min_length=1)
    node_type: str = Field(min_length=1)
    depends_on: tuple[str, ...] = ()
    status: ProductionNodeStatus = ProductionNodeStatus.pending
    attempt_no: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=2, ge=1)
    idempotency_key: str = Field(min_length=1)
    progress_current: int = Field(default=0, ge=0)
    progress_total: int = Field(default=1, ge=0)

    @model_validator(mode="after")
    def validate_runtime_state(self) -> ProductionNode:
        if self.node_key in self.depends_on:
            raise ValueError("node cannot depend on itself")
        if self.attempt_no > self.max_attempts:
            raise ValueError("attempt_no 不能超过 max_attempts")
        if self.progress_total == 0 and self.progress_current != 0:
            raise ValueError("progress_total 为 0 时 progress_current 必须为 0")
        if self.progress_total > 0 and self.progress_current > self.progress_total:
            raise ValueError("progress_current 不能超过 progress_total")
        if self.status == ProductionNodeStatus.succeeded and self.progress_current != self.progress_total:
            raise ValueError("succeeded 节点必须完成全部进度")
        if self.status == ProductionNodeStatus.retryable_failed and self.attempt_no >= self.max_attempts:
            raise ValueError("retryable_failed 节点必须保留剩余重试次数")
        return self

    @property
    def can_retry(self) -> bool:
        return self.status.is_retryable and self.attempt_no < self.max_attempts

    @classmethod
    def validate_graph(cls, nodes: Sequence[ProductionNode]) -> tuple[ProductionNode, ...]:
        graph = tuple(nodes)
        nodes_by_key: dict[str, ProductionNode] = {}
        for node in graph:
            if node.node_key in nodes_by_key:
                raise ValueError(f"duplicate node_key: {node.node_key}")
            nodes_by_key[node.node_key] = node

        for node in graph:
            for dependency_key in node.depends_on:
                if dependency_key not in nodes_by_key:
                    raise ValueError(f"unknown dependency: {dependency_key} referenced by {node.node_key}")

        visit_state: dict[str, str] = {}

        def visit(node_key: str) -> None:
            state = visit_state.get(node_key)
            if state == "visiting":
                raise ValueError(f"dependency cycle detected involving {node_key}")
            if state == "done":
                return
            visit_state[node_key] = "visiting"
            for dependency_key in nodes_by_key[node_key].depends_on:
                visit(dependency_key)
            visit_state[node_key] = "done"

        for node in graph:
            visit(node.node_key)

        return graph


class ProductionJob(_FrozenModel):
    job_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    delivery_variant_id: str = Field(min_length=1)
    status: ProductionJobStatus = ProductionJobStatus.queued
    current_stage: str = Field(default="queued", min_length=1)
    progress_current: int = Field(default=0, ge=0)
    progress_total: int = Field(default=1, ge=0)
    error_payload: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_runtime_state(self) -> ProductionJob:
        if self.progress_total == 0 and self.progress_current != 0:
            raise ValueError("progress_total 为 0 时 progress_current 必须为 0")
        if self.progress_total > 0 and self.progress_current > self.progress_total:
            raise ValueError("progress_current 不能超过 progress_total")
        if self.status == ProductionJobStatus.succeeded and self.progress_current != self.progress_total:
            raise ValueError("succeeded 父任务必须完成全部进度")
        return self


class SubtitleConfig(_FrozenModel):
    mode: str = "bilingual"
    style: str = "movie_bottom"
    position: str = "bottom_safe"
    font_size: str = "medium"
    custom_font_size: float | None = None
    safe_margin: int = Field(default=48, ge=0)

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, value: str) -> str:
        normalized = "bilingual" if value == "bilingual_burned_in" else value
        if normalized not in _SUBTITLE_MODES:
            raise ValueError("不支持的字幕语言模式")
        return normalized

    @field_validator("style")
    @classmethod
    def validate_style(cls, value: str) -> str:
        if value not in _SUBTITLE_STYLES:
            raise ValueError("不支持的字幕样式")
        return value

    @field_validator("position")
    @classmethod
    def validate_position(cls, value: str) -> str:
        if value not in _SUBTITLE_POSITIONS:
            raise ValueError("不支持的字幕位置")
        return value

    @field_validator("font_size")
    @classmethod
    def validate_font_size(cls, value: str) -> str:
        if value not in _SUBTITLE_FONT_SIZES:
            raise ValueError("不支持的字幕字号")
        return value

    @model_validator(mode="after")
    def validate_custom_font_size(self) -> SubtitleConfig:
        if self.font_size == "custom":
            if self.custom_font_size is None or not 18 <= self.custom_font_size <= 120:
                raise ValueError("自定义字幕字号必须在 18 到 120 之间")
            return self
        object.__setattr__(self, "custom_font_size", None)
        return self


class VoiceConfig(_FrozenModel):
    provider: str = _DEFAULT_VOICE_PROVIDER
    model: str = _DEFAULT_VOICE_MODEL
    voice: str = "alloy"
    speed: float = Field(default=0.85, ge=0.25, le=4.0)
    volume: float = Field(default=1.0, ge=0.0, le=2.0)


class BgmConfig(_FrozenModel):
    asset_id: str | None = None
    volume: float = Field(default=0.18, ge=0.0, le=1.0)
    enabled: bool = True

    @model_validator(mode="after")
    def disable_without_asset(self) -> BgmConfig:
        asset_id = self.asset_id.strip() if self.asset_id else None
        if asset_id is None:
            object.__setattr__(self, "asset_id", None)
            object.__setattr__(self, "enabled", False)
        return self


class PageTurnConfig(_FrozenModel):
    """Immutable page-boundary transition choice stored in delivery snapshots."""

    preset: Literal["gentle_book", "standard_book", "brisk_book"] = "gentle_book"
    direction: Literal["right_to_left"] = "right_to_left"
    sound_enabled: bool = False
    sound_volume: float = Field(default=0.08, ge=0.0, le=0.2)

    @property
    def duration_ms(self) -> int:
        return _PAGE_TURN_PRESET_DURATIONS_MS[self.preset]


class RenderConfig(_FrozenModel):
    aspect_ratio: str = "16:9"

    @field_validator("aspect_ratio", mode="before")
    @classmethod
    def force_fairy_tale_aspect_ratio(cls, _value: Any) -> str:
        return "16:9"


class ConcurrencyConfig(_FrozenModel):
    image: int = Field(default=3, ge=1)
    tts: int = Field(default=5, ge=1)


class RetryConfig(_FrozenModel):
    max_attempts: int = Field(default=2, ge=1, le=2)


class FairyTaleCreativeSettings(_FrozenModel):
    pacing: Literal["auto", "relaxed", "standard", "brisk"] = "auto"
    adaptation_strength: Literal["source_faithful", "child_friendly", "short_video"] = "source_faithful"
    visual_style_preset: str = Field(default="european_fairy_tale_comic_v1", min_length=1)
    visual_style: str = ""
    character_visual_direction: str = ""
    reference_report_id: str | None = None
    english_voice: VoiceConfig = Field(default_factory=VoiceConfig)
    chinese_voice: VoiceConfig = Field(default_factory=VoiceConfig)
    shared_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    bgm: BgmConfig = Field(default_factory=BgmConfig)
    page_turn: PageTurnConfig = Field(default_factory=PageTurnConfig)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    aspect_ratio: str = "16:9"
    delivery_languages: tuple[str, str] = ("en", "zh")

    @field_validator("aspect_ratio", mode="before")
    @classmethod
    def force_fairy_tale_aspect_ratio(cls, _value: Any) -> str:
        return "16:9"

    @field_validator("delivery_languages", mode="before")
    @classmethod
    def force_bilingual_delivery(cls, _value: Any) -> tuple[str, str]:
        return ("en", "zh")

    @model_validator(mode="after")
    def apply_shared_volume(self) -> FairyTaleCreativeSettings:
        object.__setattr__(
            self,
            "english_voice",
            self.english_voice.model_copy(update={"volume": self.shared_volume}),
        )
        object.__setattr__(
            self,
            "chinese_voice",
            self.chinese_voice.model_copy(update={"volume": self.shared_volume}),
        )
        return self

    @property
    def config_hash(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ProductionConfigSnapshot(_FrozenModel):
    subtitle: SubtitleConfig = Field(default_factory=SubtitleConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    bgm: BgmConfig = Field(default_factory=BgmConfig)
    page_turn: PageTurnConfig = Field(default_factory=PageTurnConfig)
    render: RenderConfig = Field(default_factory=RenderConfig)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)

    @property
    def config_hash(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def from_project(
        cls,
        project: Any,
        *,
        language: str = "en",
        payload: Mapping[str, Any] | None = None,
        voice_runtime: Any | None = None,
    ) -> ProductionConfigSnapshot:
        """Merge project defaults, project settings, the request payload and the voice runtime (in that order)."""
        merged: dict[str, Any] = {}
        project_subtitle = getattr(project, "subtitle_config_json", None)
        if isinstance(project_subtitle, Mapping):
            merged.update(dict(project_subtitle))
        project_settings = getattr(project, "settings", None)
        if isinstance(project_settings, Mapping):
            merged.update(_project_settings_overrides(project_settings))
        if getattr(project, "aspect_ratio", None) is not None:
            merged["aspect_ratio"] = project.aspect_ratio

        explicit_mode = _extract_explicit_subtitle_mode(payload)
        if payload:
            _merge_request_payload(merged, payload)
        if voice_runtime is not None:
            _merge_voice_runtime(merged, voice_runtime)
        if _normalize_language(language) == "zh" and explicit_mode is None:
            # Chinese deliveries choose their own subtitle mode unless the request set one.
            merged.pop("subtitle_mode", None)
            if isinstance(merged.get("subtitle"), dict):
                merged["subtitle"] = {key: value for key, value in merged["subtitle"].items() if key != "mode"}
        return normalize_delivery_config(language, merged)


_PROJECT_MAPPING_SETTINGS = ("subtitle", "concurrency", "retry")
_PROJECT_SCALAR_SETTINGS = ("voice_volume", "bgm_volume", "bgm_asset_id")


def _project_settings_overrides(project_settings: Mapping[str, Any]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for key in _PROJECT_MAPPING_SETTINGS:
        if isinstance(project_settings.get(key), Mapping):
            overrides[key] = dict(project_settings[key])
    for key in _PROJECT_SCALAR_SETTINGS:
        if key in project_settings:
            overrides[key] = project_settings[key]
    tts_style = project_settings.get("tts_style")
    if isinstance(tts_style, Mapping):
        for key in ("voice", "speed"):
            if key in tts_style:
                overrides[key] = tts_style[key]
    return overrides


def _merge_request_payload(merged: dict[str, Any], payload: Mapping[str, Any]) -> None:
    """Request fields win; a partial voice mapping keeps the project's plain voice name."""
    payload_data = dict(payload)
    if (
        isinstance(payload_data.get("voice"), Mapping)
        and merged.get("voice") is not None
        and not isinstance(merged.get("voice"), Mapping)
        and "voice" not in payload_data["voice"]
    ):
        payload_data["voice"] = {"voice": merged["voice"], **payload_data["voice"]}
    merged.update(payload_data)


def _merge_voice_runtime(merged: dict[str, Any], voice_runtime: Any) -> None:
    merged_voice = dict(merged.get("voice") or {}) if isinstance(merged.get("voice"), Mapping) else {}
    if merged.get("voice") is not None and not isinstance(merged.get("voice"), Mapping):
        merged_voice["voice"] = merged["voice"]
    merged_voice.update(_voice_runtime_payload(voice_runtime))
    merged["voice"] = merged_voice


class _DeliveryConfigPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subtitle: Mapping[str, Any] | None = None
    voice: Any = None
    bgm: Mapping[str, Any] | None = None
    page_turn: Mapping[str, Any] | None = None
    render: Mapping[str, Any] | None = None
    concurrency: Mapping[str, Any] | None = None
    retry: Mapping[str, Any] | None = None
    subtitle_mode: str | None = None
    subtitle_style: str | None = None
    subtitle_position: str | None = None
    subtitle_font_size: str | None = None
    subtitle_custom_font_size: float | None = None
    subtitle_safe_margin: int | None = None
    provider: str | None = None
    model: str | None = None
    voice_name: str | None = None
    speed: float | None = None
    voice_volume: float | None = None
    bgm_asset_id: str | None = None
    bgm_volume: float | None = None
    aspect_ratio: str | None = None
    image_concurrency: int | None = None
    tts_concurrency: int | None = None
    max_attempts: int | None = None
    retry_max_attempts: int | None = None


class _FairyTaleCreativeSettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pacing: str | None = None
    adaptation_strength: str | None = None
    visual_style_preset: str | None = None
    visual_style: str | None = None
    character_visual_direction: str | None = None
    reference_report_id: str | None = None
    english_voice: Mapping[str, Any] | None = None
    chinese_voice: Mapping[str, Any] | None = None
    shared_volume: float | None = None
    bgm: Mapping[str, Any] | None = None
    page_turn: Mapping[str, Any] | None = None
    render: Mapping[str, Any] | None = None
    concurrency: Mapping[str, Any] | None = None
    retry: Mapping[str, Any] | None = None
    aspect_ratio: str | None = None
    delivery_languages: tuple[str, ...] | None = None

    # Legacy delivery snapshot fields remain readable during migration.
    voice: Any = None
    speed: float | None = None
    voice_volume: float | None = None
    provider: str | None = None
    model: str | None = None
    voice_name: str | None = None
    subtitle: Mapping[str, Any] | None = None
    subtitle_mode: str | None = None
    subtitle_style: str | None = None
    subtitle_position: str | None = None
    subtitle_font_size: str | None = None
    subtitle_custom_font_size: float | None = None
    subtitle_safe_margin: int | None = None
    bgm_asset_id: str | None = None
    bgm_volume: float | None = None
    image_concurrency: int | None = None
    tts_concurrency: int | None = None
    max_attempts: int | None = None
    retry_max_attempts: int | None = None


def normalize_fairy_tale_creative_settings(
    payload: Mapping[str, Any] | None,
) -> FairyTaleCreativeSettings:
    raw_input = dict(payload or {})
    _reject_removed_fairy_tale_settings(raw_input)
    validated_payload = _FairyTaleCreativeSettingsPayload.model_validate(raw_input)
    raw_payload = validated_payload.model_dump(exclude_none=True)

    legacy_voice = _build_section_payload(
        raw_payload,
        "voice",
        aliases={
            "provider": "provider",
            "model": "model",
            "voice_name": "voice",
            "speed": "speed",
            "voice_volume": "volume",
        },
        redacted_keys=_VOICE_REDACTED_KEYS,
        allow_scalar_section=True,
    )
    if "voice" in raw_payload and not isinstance(raw_payload["voice"], Mapping):
        legacy_voice["voice"] = raw_payload["voice"]

    english_voice = dict(legacy_voice)
    if isinstance(raw_payload.get("english_voice"), Mapping):
        english_voice.update(
            _build_section_payload(
                raw_payload,
                "english_voice",
                aliases={},
                redacted_keys=_VOICE_REDACTED_KEYS,
            )
        )
    if not english_voice:
        english_voice = {"voice": "alloy", "speed": 1.0}
    chinese_voice = dict(legacy_voice)
    if isinstance(raw_payload.get("chinese_voice"), Mapping):
        chinese_voice.update(
            _build_section_payload(
                raw_payload,
                "chinese_voice",
                aliases={},
                redacted_keys=_VOICE_REDACTED_KEYS,
            )
        )
    if not chinese_voice:
        chinese_voice = {"voice": "bingtang", "speed": 1.05}

    shared_volume = raw_payload.get("shared_volume")
    if shared_volume is None:
        shared_volume = raw_payload.get("voice_volume")
    if shared_volume is None:
        shared_volume = english_voice.get("volume", chinese_voice.get("volume", 1.0))

    return FairyTaleCreativeSettings(
        pacing=raw_payload.get("pacing", "auto"),
        adaptation_strength=raw_payload.get("adaptation_strength", "source_faithful"),
        visual_style_preset=raw_payload.get("visual_style_preset", "european_fairy_tale_comic_v1"),
        visual_style=raw_payload.get("visual_style", ""),
        character_visual_direction=raw_payload.get("character_visual_direction", ""),
        reference_report_id=raw_payload.get("reference_report_id"),
        english_voice=VoiceConfig.model_validate(english_voice),
        chinese_voice=VoiceConfig.model_validate(chinese_voice),
        shared_volume=shared_volume,
        bgm=BgmConfig.model_validate(
            _build_section_payload(
                raw_payload,
                "bgm",
                aliases={"bgm_asset_id": "asset_id", "bgm_volume": "volume"},
            )
        ),
        page_turn=PageTurnConfig.model_validate(raw_payload.get("page_turn") or {}),
        concurrency=ConcurrencyConfig.model_validate(
            _build_section_payload(
                raw_payload,
                "concurrency",
                aliases={"image_concurrency": "image", "tts_concurrency": "tts"},
            )
        ),
        retry=RetryConfig.model_validate(
            _build_section_payload(
                raw_payload,
                "retry",
                aliases={
                    "max_attempts": "max_attempts",
                    "retry_max_attempts": "max_attempts",
                },
            )
        ),
        aspect_ratio=raw_payload.get("aspect_ratio", "16:9"),
        delivery_languages=raw_payload.get("delivery_languages", ("en", "zh")),
    )


_FAIRY_TALE_CREATIVE_SETTINGS_FIELDS = frozenset(
    {
        "pacing",
        "adaptation_strength",
        "visual_style_preset",
        "visual_style",
        "character_visual_direction",
        "reference_report_id",
        "english_voice",
        "chinese_voice",
        "shared_volume",
        "page_turn",
        "delivery_languages",
    }
)


def is_fairy_tale_creative_settings_payload(payload: Mapping[str, Any]) -> bool:
    return bool(_FAIRY_TALE_CREATIVE_SETTINGS_FIELDS.intersection(payload))


def coerce_fairy_tale_creative_settings_to_delivery_config(
    language: str,
    settings: FairyTaleCreativeSettings,
) -> ProductionConfigSnapshot:
    voice = settings.chinese_voice if _normalize_language(language) == "zh" else settings.english_voice
    return normalize_delivery_config(
        language,
        {
            "voice": voice.model_dump(mode="json"),
            "bgm": settings.bgm.model_dump(mode="json"),
            "page_turn": settings.page_turn.model_dump(mode="json"),
            "render": {"aspect_ratio": settings.aspect_ratio},
            "concurrency": settings.concurrency.model_dump(mode="json"),
            "retry": settings.retry.model_dump(mode="json"),
        },
    )


def load_production_config_snapshot(
    language: str,
    payload: Mapping[str, Any] | None,
) -> ProductionConfigSnapshot:
    raw_payload = dict(payload or {})
    if is_fairy_tale_creative_settings_payload(raw_payload):
        settings = normalize_fairy_tale_creative_settings(raw_payload)
        return coerce_fairy_tale_creative_settings_to_delivery_config(language, settings)
    return normalize_delivery_config(language, raw_payload)


def _reject_removed_fairy_tale_settings(payload: Mapping[str, Any]) -> None:
    removed_fields = {"age_range", "page_count", "target_duration_seconds"}
    if removed_fields.intersection(payload) or payload.get("pacing") == "serial":
        raise ValueError("童话漫画统一按完整长篇处理，不支持该配置")


def normalize_delivery_config(language: str, payload: Mapping[str, Any] | None) -> ProductionConfigSnapshot:
    normalized_language = _normalize_language(language)
    validated_payload = _DeliveryConfigPayload.model_validate(payload or {})
    raw_payload = validated_payload.model_dump(exclude_none=True)

    subtitle_payload = _build_section_payload(
        raw_payload,
        "subtitle",
        aliases={
            "subtitle_mode": "mode",
            "subtitle_style": "style",
            "subtitle_position": "position",
            "subtitle_font_size": "font_size",
            "subtitle_custom_font_size": "custom_font_size",
            "subtitle_safe_margin": "safe_margin",
        },
    )
    if normalized_language == "zh" and "mode" not in subtitle_payload:
        subtitle_payload["mode"] = "zh_only"

    voice_payload = _build_section_payload(
        raw_payload,
        "voice",
        aliases={
            "provider": "provider",
            "model": "model",
            "voice_name": "voice",
            "speed": "speed",
            "voice_volume": "volume",
        },
        redacted_keys=_VOICE_REDACTED_KEYS,
        allow_scalar_section=True,
    )
    if "voice" in raw_payload and not isinstance(raw_payload["voice"], Mapping):
        voice_payload["voice"] = raw_payload["voice"]

    bgm_payload = _build_section_payload(
        raw_payload,
        "bgm",
        aliases={
            "bgm_asset_id": "asset_id",
            "bgm_volume": "volume",
        },
    )
    page_turn_payload = dict(raw_payload.get("page_turn") or {})
    render_payload = _build_section_payload(
        raw_payload,
        "render",
        aliases={"aspect_ratio": "aspect_ratio"},
    )
    concurrency_payload = _build_section_payload(
        raw_payload,
        "concurrency",
        aliases={
            "image_concurrency": "image",
            "tts_concurrency": "tts",
        },
    )
    retry_payload = _build_section_payload(
        raw_payload,
        "retry",
        aliases={
            "max_attempts": "max_attempts",
            "retry_max_attempts": "max_attempts",
        },
    )

    return ProductionConfigSnapshot(
        subtitle=SubtitleConfig.model_validate(subtitle_payload),
        voice=VoiceConfig.model_validate(voice_payload),
        bgm=BgmConfig.model_validate(bgm_payload),
        page_turn=PageTurnConfig.model_validate(page_turn_payload),
        render=RenderConfig.model_validate(render_payload),
        concurrency=ConcurrencyConfig.model_validate(concurrency_payload),
        retry=RetryConfig.model_validate(retry_payload),
    )


def _normalize_language(language: str) -> str:
    normalized = str(language or "").strip().lower()
    if normalized not in _SUPPORTED_LANGUAGES:
        raise ValueError("language 只支持 en 或 zh")
    return normalized


def _extract_explicit_subtitle_mode(payload: Mapping[str, Any] | None) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    if payload.get("subtitle_mode") is not None:
        return str(payload["subtitle_mode"])
    subtitle = payload.get("subtitle")
    if isinstance(subtitle, Mapping) and subtitle.get("mode") is not None:
        return str(subtitle["mode"])
    return None


def _voice_runtime_payload(voice_runtime: Any) -> dict[str, Any]:
    runtime_data: dict[str, Any] = {}
    for source_name, target_name in (
        ("provider", "provider"),
        ("model", "model"),
        ("model_name", "model"),
        ("voice", "voice"),
        ("speed", "speed"),
        ("volume", "volume"),
        ("base_url", "base_url"),
        ("api_key", "api_key"),
        ("api_key_source", "api_key_source"),
        ("has_api_key", "has_api_key"),
        ("kind", "kind"),
    ):
        if isinstance(voice_runtime, Mapping) and source_name in voice_runtime:
            runtime_data[target_name] = voice_runtime[source_name]
        elif hasattr(voice_runtime, source_name):
            runtime_data[target_name] = getattr(voice_runtime, source_name)
    return runtime_data


def _build_section_payload(
    payload: Mapping[str, Any],
    section_name: str,
    *,
    aliases: Mapping[str, str],
    redacted_keys: set[str] | None = None,
    allow_scalar_section: bool = False,
) -> dict[str, Any]:
    section_payload: dict[str, Any] = {}
    for source_key, target_key in aliases.items():
        if source_key in payload:
            section_payload[target_key] = payload[source_key]

    section = payload.get(section_name)
    if section is not None:
        if not isinstance(section, Mapping):
            if allow_scalar_section:
                return section_payload
            raise ValidationError.from_exception_data(
                "ProductionConfigSnapshot",
                [
                    {
                        "type": "dict_type",
                        "loc": (section_name,),
                        "input": section,
                    }
                ],
            )
        for key, value in section.items():
            if redacted_keys and key in redacted_keys:
                continue
            section_payload[key] = value
    return section_payload
