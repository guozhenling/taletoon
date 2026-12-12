from __future__ import annotations

from taletoon.picturebook.schemas import AudioBytesResult


def _stub_provider(text: str, voice: str, speed: float) -> AudioBytesResult:
    return AudioBytesResult(
        audio_bytes=f"{voice}:{text}".encode(),
        duration_ms=500,
        mime_type="audio/mpeg",
        extension=".mp3",
    )


def test_voice_catalog_groups_only_cached_english_and_chinese_choices(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    from taletoon.picturebook.voice_catalog import list_fairy_tale_voices, seed_fairy_tale_voice_previews

    seeded = seed_fairy_tale_voice_previews(provider=_stub_provider)
    catalog = list_fairy_tale_voices()

    assert set(catalog) == {"en", "zh"}
    assert seeded == sum(len(voices) for voices in catalog.values())
    assert {voice["language"] for voices in catalog.values() for voice in voices} == {"en", "zh"}
    assert all(voice["preview_path"] for voices in catalog.values() for voice in voices)


def test_voice_catalog_lists_choosable_voices_before_any_preview_is_cached(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    from taletoon.picturebook.voice_catalog import list_fairy_tale_voices

    catalog = list_fairy_tale_voices()

    assert len(catalog["en"]) == 4 and len(catalog["zh"]) == 4
    assert all(voice["preview_path"] == "" for voices in catalog.values() for voice in voices)


def test_voice_catalog_follows_the_configured_tts_provider(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    from taletoon.picturebook.voice_catalog import list_fairy_tale_voices

    openai_ids = {voice["voice_id"] for voices in list_fairy_tale_voices().values() for voice in voices}
    monkeypatch.setenv("TTS_BASE_URL", "https://api.xiaomimimo.com/v1/chat/completions")
    monkeypatch.setenv("TTS_MODEL", "mimo-v2-tts")
    mimo_ids = {voice["voice_id"] for voices in list_fairy_tale_voices().values() for voice in voices}

    assert "coral" in openai_ids and "chloe" not in openai_ids
    assert "chloe" in mimo_ids and "coral" not in mimo_ids


def test_seed_script_uses_injected_provider_and_is_idempotent(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    from scripts.seed_fairy_tale_voice_previews import main

    calls = 0

    def provider(text: str, voice: str, speed: float) -> AudioBytesResult:
        nonlocal calls
        calls += 1
        return _stub_provider(text, voice, speed)

    assert main(provider) == 8
    assert calls == 8
    assert main(provider) == 0
    assert calls == 8
