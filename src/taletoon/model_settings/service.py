"""Model configuration: one source, ``.env``.

Every provider reads its settings from ``.env`` (or the process environment)
through this module. The settings page shows the values in effect and where
each one comes from; it does not edit them. Rows that the old settings page
saved in the database no longer apply, and ``legacy_saved_settings`` lists any
that differ so nobody loses a value they relied on. Response models never
carry an ``api_key`` field.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

from taletoon.config import Settings
from taletoon.db.repositories import get_model_setting
from taletoon.db.session import session_scope
from taletoon.model_settings.schemas import (
    ImageCanvasProfile,
    ModelSettingsResponse,
    MultimodalStrategy,
    SafeImageModelSettings,
    SafeModelSettings,
    SafeMultimodalModelSettings,
)

_DEFAULT_CAPABILITIES = ["text", "image", "video", "audio"]


@dataclass(frozen=True)
class ProviderRuntimeConfig:
    kind: Literal["image", "tts"]
    provider: str
    base_url: str
    model_name: str
    api_key: str | None
    has_api_key: bool
    api_key_source: str | None = None


def read_env_file_values() -> dict[str, str]:
    values: dict[str, str] = {}
    for filename in (".env.local", ".env"):
        path = Path(filename)
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, value = stripped.split("=", 1)
            values.setdefault(name.strip(), value.strip().strip("'\""))
    return values


def _has_any_env_key(*names: str) -> bool:
    file_values = read_env_file_values()
    return any(bool(os.environ.get(name) or file_values.get(name)) for name in names)


def _first_config_value(
    settings_value: str | None, file_values: dict[str, str], *env_names: str
) -> tuple[str | None, str | None]:
    if settings_value:
        return settings_value, "settings"
    for name in env_names:
        if file_values.get(name):
            return file_values[name], name
    for name in env_names:
        if os.environ.get(name):
            return os.environ[name], name
    return None, None


def _first_secret_value(
    settings_value: str | None, file_values: dict[str, str], *env_names: str
) -> tuple[str | None, str | None]:
    if settings_value:
        return settings_value, "settings"
    for name in env_names:
        if file_values.get(name):
            return file_values[name], name
    for name in env_names:
        if os.environ.get(name):
            return os.environ[name], name
    return None, None


def resolve_provider_runtime_config(kind: Literal["image", "tts"]) -> ProviderRuntimeConfig:
    """Resolve a provider's runtime config. ``.env`` (and the process environment) is the only source."""
    settings = Settings()
    file_values = read_env_file_values()
    if kind == "image":
        resolved_base_url, _ = _first_config_value(
            None, file_values, "IMAGE_API_BASE_URL", "IMAGE_BASE_URL", "OPENAI_BASE_URL"
        )
        api_key, source = _first_secret_value(settings.image_api_key, file_values, "IMAGE_API_KEY", "OPENAI_API_KEY")
        return ProviderRuntimeConfig(
            kind=kind,
            provider=settings.image_provider,
            base_url=resolved_base_url or settings.image_base_url,
            model_name=settings.image_model,
            api_key=api_key,
            has_api_key=bool(api_key),
            api_key_source=source,
        )
    resolved_base_url, _ = _first_config_value(settings.tts_base_url, file_values, "TTS_BASE_URL", "OPENAI_BASE_URL")
    api_key, source = _first_secret_value(settings.tts_api_key, file_values, "TTS_API_KEY", "OPENAI_API_KEY")
    return ProviderRuntimeConfig(
        kind=kind,
        provider=settings.tts_provider,
        base_url=resolved_base_url or "https://api.openai.com",
        model_name=settings.tts_model or "gpt-4o-mini-tts",
        api_key=api_key,
        has_api_key=bool(api_key),
        api_key_source=source,
    )


def image_model_options(settings: Settings | None = None) -> list[str]:
    """Models the image tool offers: the configured one first, then ``IMAGE_MODELS``."""
    settings = settings or Settings()
    names = [settings.image_model, *settings.image_models.split(",")]
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))


def _text_from_env(settings: Settings) -> SafeModelSettings:
    return SafeModelSettings(
        provider="openai_compatible",
        base_url=settings.llm_base_url,
        model_name=settings.llm_model,
        enabled=bool(settings.llm_base_url and settings.llm_model),
        has_api_key=bool(settings.llm_api_key),
    )


def _multimodal_from_env(settings: Settings) -> SafeMultimodalModelSettings:
    return SafeMultimodalModelSettings(
        provider=settings.multimodal_provider,
        base_url=settings.multimodal_base_url,
        model_name=settings.multimodal_model,
        enabled=settings.multimodal_enabled,
        has_api_key=bool(settings.multimodal_api_key),
        capabilities=_DEFAULT_CAPABILITIES,
        strategy=MultimodalStrategy(
            max_video_seconds=settings.multimodal_max_video_seconds,
            max_frames=settings.multimodal_max_frames,
            frame_strategy="opening_dense",
            analyze_audio=settings.multimodal_analyze_audio,
            save_intermediate_frames=False,
        ),
    )


def _image_from_env(settings: Settings) -> SafeImageModelSettings:
    file_values = read_env_file_values()
    resolved_base_url, _ = _first_config_value(
        None, file_values, "IMAGE_API_BASE_URL", "IMAGE_BASE_URL", "OPENAI_BASE_URL"
    )
    return SafeImageModelSettings(
        provider=settings.image_provider,
        base_url=resolved_base_url or settings.image_base_url,
        model_name=settings.image_model,
        enabled=settings.image_model_enabled,
        has_api_key=bool(settings.image_api_key) or _has_any_env_key("IMAGE_API_KEY", "OPENAI_API_KEY"),
    )


def _tts_from_env(settings: Settings) -> SafeModelSettings:
    return SafeModelSettings(
        provider=settings.tts_provider,
        base_url=settings.tts_base_url,
        model_name=settings.tts_model,
        enabled=settings.tts_model_enabled,
        has_api_key=bool(settings.tts_api_key) or _has_any_env_key("TTS_API_KEY", "OPENAI_API_KEY"),
    )


def image_canvas_profile_from_env(settings: Settings | None = None) -> ImageCanvasProfile | None:
    """The canvas profile declared by IMAGE_CANVAS_SIZE, or None when unset or invalid."""
    sizes = [size.strip() for size in (settings or Settings()).image_canvas_size.split(",") if size.strip()]
    if not sizes:
        return None
    try:
        return ImageCanvasProfile(profile_id="env-image-canvas", supported_sizes=sizes, comic_landscape_size=sizes[0])
    except ValueError:
        return None


def get_model_settings() -> ModelSettingsResponse:
    """The model configuration in effect, from ``.env``. Never returns keys."""
    settings = Settings()
    image = _image_from_env(settings).model_copy(
        update={"image_canvas_profile": image_canvas_profile_from_env(settings)}
    )
    return ModelSettingsResponse(
        text=_text_from_env(settings),
        multimodal=_multimodal_from_env(settings),
        image=image,
        tts=_tts_from_env(settings),
    )


# (kind, label, [(field label, env var names in priority order, secret?)])
_FIELDS: list[tuple[str, str, list[tuple[str, tuple[str, ...], bool]]]] = [
    (
        "text",
        "文本模型",
        [
            ("接口地址", ("LLM_BASE_URL",), False),
            ("模型", ("LLM_MODEL",), False),
            ("密钥", ("LLM_API_KEY",), True),
            ("输出上限", ("LLM_MAX_OUTPUT_TOKENS",), False),
        ],
    ),
    (
        "image",
        "图片模型",
        [
            ("接口地址", ("IMAGE_API_BASE_URL", "IMAGE_BASE_URL", "OPENAI_BASE_URL"), False),
            ("模型", ("IMAGE_MODEL",), False),
            ("密钥", ("IMAGE_API_KEY", "OPENAI_API_KEY"), True),
            ("图片尺寸", ("IMAGE_CANVAS_SIZE",), False),
            ("同时生成", ("IMAGE_CONCURRENCY",), False),
        ],
    ),
    (
        "tts",
        "配音模型",
        [
            ("服务商", ("TTS_PROVIDER",), False),
            ("接口地址", ("TTS_BASE_URL", "OPENAI_BASE_URL"), False),
            ("模型", ("TTS_MODEL",), False),
            ("密钥", ("TTS_API_KEY", "OPENAI_API_KEY"), True),
            ("同时生成", ("TTS_CONCURRENCY",), False),
        ],
    ),
    (
        "multimodal",
        "多模态审核模型",
        [
            ("启用", ("MULTIMODAL_ENABLED",), False),
            ("接口地址", ("MULTIMODAL_BASE_URL",), False),
            ("模型", ("MULTIMODAL_MODEL",), False),
            ("密钥", ("MULTIMODAL_API_KEY",), True),
        ],
    ),
    (
        "downloads",
        "下载位置",
        [
            ("图片文件夹", ("IMAGE_DOWNLOAD_DIR",), False),
            ("视频文件夹", ("VIDEO_DOWNLOAD_DIR",), False),
        ],
    ),
]

_DEFAULTS = {
    "LLM_MAX_OUTPUT_TOKENS": "16000",
    "IMAGE_CONCURRENCY": "3",
    "TTS_CONCURRENCY": "5",
    "TTS_PROVIDER": "openai_compatible",
}


def effective_configuration() -> list[dict]:
    """Each setting as it is in effect, and where it comes from. Keys are shown only as set / not set."""
    file_values = read_env_file_values()
    groups = []
    for kind, label, fields in _FIELDS:
        rows = []
        for field_label, names, secret in fields:
            value, source = None, None
            for name in names:
                if os.environ.get(name):
                    value, source = os.environ[name], f"环境变量 {name}"
                    break
                if file_values.get(name):
                    value, source = file_values[name], f".env 的 {name}"
                    break
            if value is None and names[0] in _DEFAULTS:
                value, source = _DEFAULTS[names[0]], "默认值"
            rows.append(
                {
                    "label": field_label,
                    "env": names[0],
                    "value": ("已设置" if value else "未设置") if secret else (value or "未设置"),
                    "set": bool(value),
                    "source": source or f"未设置（在 .env 写 {names[0]}=…）",
                }
            )
        groups.append({"kind": kind, "label": label, "fields": rows})
    return groups


def legacy_saved_settings() -> list[str]:
    """Values the old settings page saved in the database. They no longer apply; list them so
    nobody loses a setting they relied on."""
    settings = Settings()
    effective = get_model_settings()
    notes = []
    with session_scope(settings.database_url) as session:
        for kind in ("text", "multimodal", "image", "tts"):
            row = get_model_setting(session, kind)
            if row is None:
                continue
            current = getattr(effective, kind)
            for field, saved in (("base_url", row.base_url), ("model_name", row.model_name)):
                if saved and saved != getattr(current, field):
                    notes.append(
                        f"{_KIND_LABELS[kind]}的{_FIELD_LABELS[field]}：旧设置页保存的是 {saved}，现在使用 .env 里的 {getattr(current, field) or '（未设置）'}"
                    )
    return notes


_KIND_LABELS = {"text": "文本模型", "multimodal": "多模态审核模型", "image": "图片模型", "tts": "配音模型"}
_FIELD_LABELS = {"base_url": "接口地址", "model_name": "模型"}


def production_model_gaps() -> list[str]:
    """What automatic comic production still needs, checked before anything is paid for.

    Production runs text planning, page images, a multimodal character review
    of every page, and narration. Each must have a key (and multimodal must be
    switched on with an endpoint), or the run would stop midway.
    """
    settings = Settings()
    gaps = []
    if not settings.llm_api_key:
        gaps.append("文本模型：在 .env 设置 LLM_API_KEY")
    if not resolve_provider_runtime_config("image").has_api_key:
        gaps.append("图片模型：在 .env 设置 IMAGE_API_KEY")
    if get_model_settings().image.image_canvas_profile is None:
        gaps.append("图片尺寸：在 .env 设置 IMAGE_CANVAS_SIZE=2048x1152（16:9 尺寸）")
    if not (settings.multimodal_enabled and settings.multimodal_base_url and settings.multimodal_api_key):
        gaps.append("多模态模型（逐页审核角色）：设置 MULTIMODAL_ENABLED=true、MULTIMODAL_BASE_URL、MULTIMODAL_API_KEY")
    if not resolve_provider_runtime_config("tts").has_api_key:
        gaps.append("配音模型：在 .env 设置 TTS_API_KEY")
    return gaps
