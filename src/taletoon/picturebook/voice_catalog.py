"""Cached voice samples for the fairy-tale creative-settings picker."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from taletoon.picturebook.schemas import AudioBytesResult
from taletoon.picturebook.storage import get_picturebook_output_root, write_project_file
from taletoon.picturebook.tts_client import _default_tts_provider, _invoke_tts_provider

VoicePreviewProvider = Callable[..., AudioBytesResult]

_PREVIEW_PROJECT_ID = "_fairy-tale-voice-previews"
_PREVIEW_DIRECTORY = "voice-previews"
_PREVIEW_EXTENSIONS = (".mp3", ".wav")
_PREVIEW_SAMPLES = {
    "en": "Once upon a time, a little adventure was about to begin.",
    "zh": "从前，有一段奇妙的小冒险即将开始。",
}
# Voice names belong to a TTS provider: MiMo's named voices, OpenAI's
# multilingual ones, or Google Cloud's Chirp 3: HD voices. The picker offers the set for the configured provider.
_MIMO_VOICES = (
    {"voice_id": "chloe", "language": "en", "label": "Chloe", "provider_voice": "Chloe"},
    {"voice_id": "mia", "language": "en", "label": "Mia", "provider_voice": "Mia"},
    {"voice_id": "milo", "language": "en", "label": "Milo", "provider_voice": "Milo"},
    {"voice_id": "dean", "language": "en", "label": "Dean", "provider_voice": "Dean"},
    {"voice_id": "bingtang", "language": "zh", "label": "冰糖", "provider_voice": "冰糖"},
    {"voice_id": "moli", "language": "zh", "label": "茉莉", "provider_voice": "茉莉"},
    {"voice_id": "suda", "language": "zh", "label": "苏打", "provider_voice": "苏打"},
    {"voice_id": "baihua", "language": "zh", "label": "白桦", "provider_voice": "白桦"},
)
_OPENAI_VOICES = (
    {"voice_id": "coral", "language": "en", "label": "Coral", "provider_voice": "coral"},
    {"voice_id": "nova", "language": "en", "label": "Nova", "provider_voice": "nova"},
    {"voice_id": "fable", "language": "en", "label": "Fable", "provider_voice": "fable"},
    {"voice_id": "onyx", "language": "en", "label": "Onyx", "provider_voice": "onyx"},
    {"voice_id": "shimmer", "language": "zh", "label": "Shimmer（多语言）", "provider_voice": "shimmer"},
    {"voice_id": "sage", "language": "zh", "label": "Sage（多语言）", "provider_voice": "sage"},
    {"voice_id": "alloy", "language": "zh", "label": "Alloy（多语言）", "provider_voice": "alloy"},
    {"voice_id": "echo", "language": "zh", "label": "Echo（多语言）", "provider_voice": "echo"},
)
_GOOGLE_VOICES = tuple(
    {
        "voice_id": f"{locale}-Chirp3-HD-{name}",
        "language": language,
        "label": label,
        "provider_voice": f"{locale}-Chirp3-HD-{name}",
    }
    for language, locale in (("en", "en-US"), ("zh", "cmn-CN"))
    for name, label in (
        ("Kore", "Kore（女声）"),
        ("Aoede", "Aoede（女声）"),
        ("Puck", "Puck（男声）"),
        ("Charon", "Charon（男声）"),
    )
)
_ALL_VOICES = _MIMO_VOICES + _OPENAI_VOICES + _GOOGLE_VOICES


class VoicePreviewUnavailable(ValueError):
    def __init__(self, *, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _active_voices() -> tuple[dict[str, str], ...]:
    """Voices of the configured TTS provider (Google Cloud, MiMo or OpenAI-compatible)."""
    from taletoon.model_settings.service import resolve_provider_runtime_config
    from taletoon.picturebook.tts_client import _is_google_tts_config, _is_mimo_chat_tts_config

    config = resolve_provider_runtime_config("tts")
    if _is_google_tts_config(config.provider, config.base_url):
        return _GOOGLE_VOICES
    return _MIMO_VOICES if _is_mimo_chat_tts_config(config.base_url, config.model_name) else _OPENAI_VOICES


def _voice_by_id(voice_id: str) -> dict[str, str] | None:
    return next((voice for voice in _ALL_VOICES if voice["voice_id"] == voice_id), None)


def _preview_path(voice_id: str) -> Path | None:
    root = get_picturebook_output_root().resolve()
    preview_root = (root / _PREVIEW_PROJECT_ID / _PREVIEW_DIRECTORY).resolve()
    if preview_root.parent.parent != root:
        raise RuntimeError("Invalid fairy-tale voice preview path")
    for extension in _PREVIEW_EXTENSIONS:
        path = (preview_root / f"{voice_id}{extension}").resolve()
        if path.parent != preview_root:
            raise RuntimeError("Invalid fairy-tale voice preview path")
        if path.is_file():
            return path
    return None


def list_fairy_tale_voices() -> dict[str, list[dict[str, str]]]:
    """Voices of the configured TTS provider; ``preview_path`` is empty until a sample is cached.

    A missing sample only disables listening: the voice can still be chosen.
    """
    grouped: dict[str, list[dict[str, str]]] = {"en": [], "zh": []}
    for voice in _active_voices():
        preview_path = _preview_path(voice["voice_id"])
        grouped[voice["language"]].append(
            {
                "voice_id": voice["voice_id"],
                "language": voice["language"],
                "label": voice["label"],
                "preview_path": str(preview_path) if preview_path else "",
            }
        )
    return grouped


def get_fairy_tale_voice_preview_path(voice_id: str) -> Path:
    if _voice_by_id(voice_id) is None:
        raise VoicePreviewUnavailable(status_code=404, detail="未找到该童话配音")
    path = _preview_path(voice_id)
    if path is None:
        raise VoicePreviewUnavailable(status_code=409, detail="该童话配音尚未缓存试听样本")
    return path


def seed_fairy_tale_voice_previews(
    *,
    provider: VoicePreviewProvider | None = None,
    force: bool = False,
) -> int:
    """Generate each approved sample once; request paths never call this function."""
    active_provider = provider or _default_tts_provider
    created = 0
    for voice in _active_voices():
        if not force and _preview_path(voice["voice_id"]) is not None:
            continue
        audio = _invoke_tts_provider(
            active_provider,
            _PREVIEW_SAMPLES[voice["language"]],
            voice["provider_voice"],
            1.0,
            None,
        )
        if audio.extension not in _PREVIEW_EXTENSIONS:
            raise ValueError("Voice preview provider must return MP3 or WAV audio")
        write_project_file(
            _PREVIEW_PROJECT_ID,
            f"{_PREVIEW_DIRECTORY}/{voice['voice_id']}{audio.extension}",
            audio.audio_bytes,
        )
        created += 1
    return created
