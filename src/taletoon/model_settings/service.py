"""Service layer for model settings (Task 1).

Reads merge persisted DB rows over environment defaults; writes record only
``has_api_key`` (the real key stays in the environment / .env). All response
models are safe-by-construction — they never carry an ``api_key`` field.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

from taletoon.config import Settings
from taletoon.db.repositories import get_model_setting, upsert_model_setting
from taletoon.db.session import session_scope
from taletoon.model_settings.schemas import (
    ImageCanvasProfile,
    ImageModelSettingsUpdate,
    ModelSettingsResponse,
    MultimodalModelSettingsUpdate,
    MultimodalStrategy,
    SafeImageModelSettings,
    SafeModelSettings,
    SafeMultimodalModelSettings,
    TextModelSettingsUpdate,
    TtsModelSettingsUpdate,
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


def _read_env_file_values() -> dict[str, str]:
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
    file_values = _read_env_file_values()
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
    """Resolve runtime provider config from the same sources the settings UI summarizes."""
    settings = Settings()
    file_values = _read_env_file_values()
    with session_scope(settings.database_url) as session:
        row = get_model_setting(session, kind)
        row_data = (
            {
                "provider": row.provider,
                "base_url": row.base_url,
                "model_name": row.model_name,
            }
            if row is not None
            else None
        )

    if kind == "image":
        provider = row_data["provider"] if row_data else settings.image_provider
        resolved_base_url, _ = _first_config_value(
            None, file_values, "IMAGE_API_BASE_URL", "IMAGE_BASE_URL", "OPENAI_BASE_URL"
        )
        base_url = row_data["base_url"] if row_data else (resolved_base_url or settings.image_base_url)
        model_name = row_data["model_name"] if row_data else settings.image_model
        api_key, source = _first_secret_value(
            settings.image_api_key,
            file_values,
            "IMAGE_API_KEY",
            "OPENAI_API_KEY",
        )
        return ProviderRuntimeConfig(
            kind=kind,
            provider=provider,
            base_url=base_url,
            model_name=model_name,
            api_key=api_key,
            has_api_key=bool(api_key),
            api_key_source=source,
        )

    provider = row_data["provider"] if row_data else settings.tts_provider
    base_url = row_data["base_url"] if row_data else None
    model_name = row_data["model_name"] if row_data else settings.tts_model
    resolved_base_url, _ = _first_config_value(
        base_url or settings.tts_base_url, file_values, "TTS_BASE_URL", "OPENAI_BASE_URL"
    )
    api_key, source = _first_secret_value(settings.tts_api_key, file_values, "TTS_API_KEY", "OPENAI_API_KEY")
    return ProviderRuntimeConfig(
        kind=kind,
        provider=provider,
        base_url=resolved_base_url or "https://api.openai.com",
        model_name=model_name or "gpt-4o-mini-tts",
        api_key=api_key,
        has_api_key=bool(api_key),
        api_key_source=source,
    )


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
    file_values = _read_env_file_values()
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
    """Merge persisted model-config rows over env defaults. Never returns keys."""
    settings = Settings()
    text = _text_from_env(settings)
    multimodal = _multimodal_from_env(settings)
    image = _image_from_env(settings).model_copy(
        update={"image_canvas_profile": image_canvas_profile_from_env(settings)}
    )
    tts = _tts_from_env(settings)
    with session_scope(settings.database_url) as session:
        text_row = get_model_setting(session, "text")
        if text_row is not None:
            text = SafeModelSettings(
                provider=text_row.provider,
                base_url=text_row.base_url,
                model_name=text_row.model_name,
                enabled=text_row.enabled,
                has_api_key=text_row.has_api_key or bool(settings.llm_api_key),
                last_test_status=text_row.last_test_status,
                last_test_error=text_row.last_test_error,
            )
        multimodal_row = get_model_setting(session, "multimodal")
        if multimodal_row is not None:
            multimodal = SafeMultimodalModelSettings(
                provider=multimodal_row.provider,
                base_url=multimodal_row.base_url,
                model_name=multimodal_row.model_name,
                enabled=multimodal_row.enabled,
                has_api_key=multimodal_row.has_api_key or bool(settings.multimodal_api_key),
                capabilities=multimodal_row.capabilities_json.get("capabilities", _DEFAULT_CAPABILITIES),
                strategy=MultimodalStrategy(**(multimodal_row.strategy_json or {})),
                last_test_status=multimodal_row.last_test_status,
                last_test_error=multimodal_row.last_test_error,
            )
        image_row = get_model_setting(session, "image")
        if image_row is not None:
            image_runtime = resolve_provider_runtime_config("image")
            image_canvas_profile = image_canvas_profile_from_env(settings)
            if (profile_data := (image_row.strategy_json or {}).get("image_canvas_profile")) is not None:
                image_canvas_profile = ImageCanvasProfile.model_validate(profile_data)
            image = SafeImageModelSettings(
                provider=image_row.provider,
                base_url=image_row.base_url,
                model_name=image_row.model_name,
                enabled=image_row.enabled,
                has_api_key=image_runtime.has_api_key,
                last_test_status=image_row.last_test_status,
                last_test_error=image_row.last_test_error,
                image_canvas_profile=image_canvas_profile,
            )
        tts_row = get_model_setting(session, "tts")
        if tts_row is not None:
            tts_runtime = resolve_provider_runtime_config("tts")
            tts = SafeModelSettings(
                provider=tts_row.provider,
                base_url=tts_row.base_url,
                model_name=tts_row.model_name,
                enabled=tts_row.enabled,
                has_api_key=tts_runtime.has_api_key,
                last_test_status=tts_row.last_test_status,
                last_test_error=tts_row.last_test_error,
            )
    return ModelSettingsResponse(text=text, multimodal=multimodal, image=image, tts=tts)


def update_text_model_settings(update: TextModelSettingsUpdate) -> ModelSettingsResponse:
    """Persist text-model config. An empty key preserves the existing key status."""
    settings = Settings()
    with session_scope(settings.database_url) as session:
        existing = get_model_setting(session, "text")
        # A supplied new key wins; else env key; else the previously-stored flag.
        has_key = bool(update.api_key) or bool(settings.llm_api_key) or bool(existing and existing.has_api_key)
        upsert_model_setting(
            session,
            model_type="text",
            provider=update.provider,
            base_url=update.base_url,
            model_name=update.model_name,
            enabled=update.enabled,
            has_api_key=has_key,
        )
    return get_model_settings()


def update_multimodal_model_settings(update: MultimodalModelSettingsUpdate) -> ModelSettingsResponse:
    """Persist multimodal-model config + cost-control strategy. Empty key preserved."""
    settings = Settings()
    with session_scope(settings.database_url) as session:
        existing = get_model_setting(session, "multimodal")
        has_key = bool(update.api_key) or bool(settings.multimodal_api_key) or bool(existing and existing.has_api_key)
        upsert_model_setting(
            session,
            model_type="multimodal",
            provider=update.provider,
            base_url=update.base_url,
            model_name=update.model_name,
            enabled=update.enabled,
            capabilities_json={"capabilities": list(update.capabilities)},
            strategy_json=update.strategy.model_dump(),
            has_api_key=has_key,
        )
    return get_model_settings()


def update_image_model_settings(update: ImageModelSettingsUpdate) -> ModelSettingsResponse:
    settings = Settings()
    with session_scope(settings.database_url) as session:
        existing = get_model_setting(session, "image")
        has_key = (
            bool(update.api_key)
            or bool(settings.image_api_key)
            or _has_any_env_key("IMAGE_API_KEY", "OPENAI_API_KEY")
            or bool(existing and existing.has_api_key)
        )
        strategy_json = dict(existing.strategy_json or {}) if existing is not None else {}
        if update.image_canvas_profile is not None:
            strategy_json["image_canvas_profile"] = update.image_canvas_profile.model_dump()
        upsert_model_setting(
            session,
            model_type="image",
            provider=update.provider,
            base_url=update.base_url,
            model_name=update.model_name,
            enabled=update.enabled,
            strategy_json=strategy_json,
            has_api_key=has_key,
        )
    return get_model_settings()


def update_tts_model_settings(update: TtsModelSettingsUpdate) -> ModelSettingsResponse:
    settings = Settings()
    with session_scope(settings.database_url) as session:
        existing = get_model_setting(session, "tts")
        has_key = (
            bool(update.api_key)
            or bool(settings.tts_api_key)
            or _has_any_env_key("TTS_API_KEY", "OPENAI_API_KEY")
            or bool(existing and existing.has_api_key)
        )
        upsert_model_setting(
            session,
            model_type="tts",
            provider=update.provider,
            base_url=update.base_url,
            model_name=update.model_name,
            enabled=update.enabled,
            has_api_key=has_key,
        )
    return get_model_settings()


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
        gaps.append("图片尺寸：在 .env 设置 IMAGE_CANVAS_SIZE=1920x1080（图片模型支持的 16:9 尺寸）")
    if not (settings.multimodal_enabled and settings.multimodal_base_url and settings.multimodal_api_key):
        gaps.append("多模态模型（逐页审核角色）：设置 MULTIMODAL_ENABLED=true、MULTIMODAL_BASE_URL、MULTIMODAL_API_KEY")
    if not resolve_provider_runtime_config("tts").has_api_key:
        gaps.append("配音模型：在 .env 设置 TTS_API_KEY")
    return gaps
