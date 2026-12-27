from __future__ import annotations

from datetime import datetime
from enum import Enum
from pathlib import Path
import re

from pydantic import BaseModel, Field, field_validator

DEFAULT_BASE_URL = "https://api.openai.com"
DEFAULT_MODEL = "gpt-image-2"
DEFAULT_SIZE = "1024x1024"
DEFAULT_TIMEOUT_SECONDS = 300
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
DEFAULT_IMAGE_PROMPT = "基于参考图片生成一张高质量变体，保持主体气质和构图参考，提升画面质感。"
# The image API takes up to 16 input images per request.
MAX_REFERENCE_IMAGES = 16
# "auto" is not sent. gpt-image-2 stops at "high".
QUALITIES = ("auto", "low", "medium", "high", "xhigh", "max")
_STOPS_AT_HIGH = re.compile(r"gpt-image-2(?![.\d])", re.I)
ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class ImageGenerationMode(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    IMAGE_TEXT = "image_text"


class ImageGenerationInput(BaseModel):
    mode: ImageGenerationMode
    prompt: str = ""
    image_path: Path | None = None
    image_paths: list[Path] = Field(default_factory=list)
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    size: str = DEFAULT_SIZE
    timeout: int = DEFAULT_TIMEOUT_SECONDS
    n: int = 1
    quality: str | None = None
    background: str | None = None
    output_format: str | None = None
    output_compression: int | None = None
    style: str | None = None
    input_fidelity: str | None = None

    @field_validator("prompt")
    @classmethod
    def strip_prompt(cls, value: str) -> str:
        return value.strip()

    @field_validator("base_url", "model", "size")
    @classmethod
    def strip_required_strings(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("value cannot be empty")
        return cleaned

    @field_validator("timeout")
    @classmethod
    def validate_timeout(cls, value: int) -> int:
        if value < 1 or value > 600:
            raise ValueError("timeout must be between 1 and 600 seconds")
        return value

    @field_validator("n")
    @classmethod
    def validate_n(cls, value: int) -> int:
        if value < 1 or value > 4:
            raise ValueError("n must be between 1 and 4")
        return value

    def prompt_for_provider(self) -> str:
        if self.mode == ImageGenerationMode.IMAGE and not self.prompt:
            return DEFAULT_IMAGE_PROMPT
        return self.prompt

    def validate_mode_requirements(self) -> None:
        if len(self.effective_image_paths()) > MAX_REFERENCE_IMAGES:
            raise ValueError(f"参考图最多 {MAX_REFERENCE_IMAGES} 张")
        if self.quality in {"xhigh", "max"} and _STOPS_AT_HIGH.search(self.model):
            raise ValueError("gpt-image-2 的画质最高只到「高」")
        if self.mode == ImageGenerationMode.TEXT and not self.prompt:
            raise ValueError("文生图需要填写 prompt")
        if self.mode == ImageGenerationMode.TEXT and (self.image_path is not None or self.image_paths):
            raise ValueError("文生图不需要上传参考图")
        if (
            self.mode in {ImageGenerationMode.IMAGE, ImageGenerationMode.IMAGE_TEXT}
            and not self.effective_image_paths()
        ):
            raise ValueError("图生图需要上传参考图")
        if self.mode == ImageGenerationMode.IMAGE_TEXT and not self.prompt:
            raise ValueError("图+文生图需要填写 prompt")

    def effective_image_paths(self) -> list[Path]:
        if self.image_paths:
            return self.image_paths
        if self.image_path is not None:
            return [self.image_path]
        return []


class GenerationRun(BaseModel):
    """One model's answer to one request. Runs started together share ``batch_id``."""

    run_id: str
    batch_id: str
    created_at: datetime
    prompt: str
    model: str
    size: str
    quality: str = "auto"
    count: int = 1
    seconds: float = 0.0
    references: list[str] = Field(default_factory=list)
    images: list[str] = Field(default_factory=list)


class GeneratedImage(BaseModel):
    filename: str
    path: str
    download_url: str
    created_at: datetime
    mode: str
    model: str
    size: str


class ImageGenerationResult(BaseModel):
    images: list[GeneratedImage] = Field(default_factory=list)
    run: GenerationRun | None = None
