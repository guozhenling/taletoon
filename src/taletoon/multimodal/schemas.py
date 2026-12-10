"""Normalized schemas for multimodal analysis (Task 2).

The model returns a ``MultimodalAnalysisResult`` of normalized sections
(cover_style / video_structure / audio_style / shot_storyboard /
creative_patterns) plus an optional ``GenerationAssets`` package — storyboard,
character, BGM, voice, cover, and full video-generation prompts meant for
external generation tools, never directly rendered videos.

Safety boundary: ``GenerationAssets.negative_prompt`` is required (min length
10) and the prompts are designed to instruct downstream tools NOT to clone a
benchmark creator's face, voice, room, outfit, watermark, logo, or exact shot
sequence.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AnalysisStatus = Literal["pending", "success", "failed", "skipped"]
Modality = Literal["text", "image", "video", "audio"]


class MultimodalContentInput(BaseModel):
    """What the analyzer hands to the multimodal client for one content item."""

    platform: str
    creator_id: str
    content_id: str
    title: str = ""
    description: str = ""
    cover_url: str | None = None
    video_url: str | None = None
    audio_url: str | None = None
    frame_paths: list[str] = Field(default_factory=list)
    modalities: list[Modality] = Field(default_factory=lambda: ["image", "video", "audio"])


class GenerationAssets(BaseModel):
    """Creative-asset package for external video/cover/voice/BGM tools.

    These are structured prompts (storyboard + per-modality prompts + a full
    video-generation prompt), not rendered media. ``negative_prompt`` is
    required and must forbid cloning a benchmark creator's protected expression.
    """

    shot_storyboard: list[dict] = Field(default_factory=list)
    character_prompt: str = ""
    bgm_prompt: str = ""
    voice_prompt: str = ""
    cover_prompt: str = ""
    video_generation_prompt: str = ""
    negative_prompt: str = Field(min_length=10)
    adaptation_notes: list[str] = Field(default_factory=list)


class MultimodalAnalysisResult(BaseModel):
    """Normalized multimodal analysis output (provider-neutral)."""

    cover_style: dict = Field(default_factory=dict)
    video_structure: dict = Field(default_factory=dict)
    audio_style: dict = Field(default_factory=dict)
    shot_storyboard: dict = Field(default_factory=dict)
    creative_patterns: dict = Field(default_factory=dict)
    generation_assets: GenerationAssets | None = None
    raw_model_response: dict = Field(default_factory=dict)


class PersistedMultimodalAnalysis(BaseModel):
    """The read shape of a persisted multimodal analysis row."""

    platform: str
    creator_id: str
    content_id: str
    model_provider: str
    model_name: str
    input_modalities: list[Modality]
    analysis_status: AnalysisStatus
    result: MultimodalAnalysisResult | None = None
    error_message: str | None = None
