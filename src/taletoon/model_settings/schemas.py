"""Safe model-configuration API (Task 1).

Pydantic schemas for the model-settings endpoints. "Safe" here means API keys
are never serialized: the response models only carry ``has_api_key``. The
update models accept an optional ``api_key`` but the service stores only the
boolean presence, keeping the secret in the environment / .env.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Capability = Literal["text", "image", "video", "audio"]
FrameStrategy = Literal["opening_dense", "uniform", "scene_change"]
ModelType = Literal["text", "multimodal", "image", "tts"]


class MultimodalStrategy(BaseModel):
    """Cost-control knobs for multimodal analysis (max video seconds, max frames, etc.)."""

    max_video_seconds: int = Field(default=90, ge=1, le=600)
    max_frames: int = Field(default=12, ge=1, le=600)
    frame_strategy: FrameStrategy = "opening_dense"
    analyze_audio: bool = True
    generate_assets: bool = True
    save_intermediate_frames: bool = False


class ImageCanvasProfile(BaseModel):
    """A Provider-declared, exact-16:9 request profile for comic pages."""

    profile_id: str = Field(default="image-canvas-profile", min_length=1)
    supported_sizes: list[str] = Field(min_length=1)
    comic_landscape_size: str
    enforce_exact_aspect_ratio: Literal[True] = True
    allow_letterbox: Literal[False] = False
    allow_crop: Literal[False] = False

    @staticmethod
    def _parse_size(size: str) -> tuple[int, int]:
        parts = size.split("x")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError("image canvas sizes must use positive integer WIDTHxHEIGHT values")
        width, height = (int(part) for part in parts)
        if width <= 0 or height <= 0:
            raise ValueError("image canvas sizes must use positive integer WIDTHxHEIGHT values")
        return width, height

    @model_validator(mode="after")
    def validate_landscape_sizes(self) -> ImageCanvasProfile:
        if self.comic_landscape_size not in self.supported_sizes:
            raise ValueError("comic_landscape_size must be one of supported_sizes")
        for size in self.supported_sizes:
            width, height = self._parse_size(size)
            if width * 9 != height * 16:
                raise ValueError("image canvas sizes must be exact 16:9")
        return self


class SafeModelSettings(BaseModel):
    """Read-side model settings — no api_key field, only has_api_key."""

    provider: str
    base_url: str
    model_name: str
    enabled: bool
    has_api_key: bool
    last_test_status: str | None = None
    last_test_error: str | None = None


class SafeMultimodalModelSettings(SafeModelSettings):
    capabilities: list[Capability]
    strategy: MultimodalStrategy


class SafeImageModelSettings(SafeModelSettings):
    image_canvas_profile: ImageCanvasProfile | None = None


class ModelSettingsResponse(BaseModel):
    text: SafeModelSettings
    multimodal: SafeMultimodalModelSettings
    image: SafeImageModelSettings
    tts: SafeModelSettings


class TextModelSettingsUpdate(BaseModel):
    provider: str = "openai_compatible"
    base_url: str
    model_name: str
    api_key: str | None = None
    enabled: bool = True

    @field_validator("api_key")
    @classmethod
    def normalize_empty_key(cls, value: str | None) -> str | None:
        # Empty string → None so "leave the field blank to keep the existing key"
        # reads as "no new key supplied", not "clear the key".
        return value or None


class MultimodalModelSettingsUpdate(BaseModel):
    provider: str = "mimo"
    base_url: str
    model_name: str = "mimo-v2.5"
    api_key: str | None = None
    enabled: bool = True
    capabilities: list[Capability] = Field(default_factory=lambda: ["text", "image", "video", "audio"])
    strategy: MultimodalStrategy = Field(default_factory=MultimodalStrategy)

    @field_validator("api_key")
    @classmethod
    def normalize_empty_key(cls, value: str | None) -> str | None:
        return value or None


class ImageModelSettingsUpdate(BaseModel):
    provider: str = "openai_compatible"
    base_url: str
    model_name: str = "gpt-image-2"
    api_key: str | None = None
    enabled: bool = True
    image_canvas_profile: ImageCanvasProfile | None = None

    @field_validator("api_key")
    @classmethod
    def normalize_empty_key(cls, value: str | None) -> str | None:
        return value or None


class TtsModelSettingsUpdate(BaseModel):
    provider: str = "openai_compatible"
    base_url: str
    model_name: str = "gpt-4o-mini-tts"
    api_key: str | None = None
    enabled: bool = True

    @field_validator("api_key")
    @classmethod
    def normalize_empty_key(cls, value: str | None) -> str | None:
        return value or None
