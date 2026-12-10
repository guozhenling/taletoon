"""Seed approved fairy-tale voice samples into the controlled local cache."""

from __future__ import annotations

from taletoon.picturebook.voice_catalog import VoicePreviewProvider, seed_fairy_tale_voice_previews


def main(provider: VoicePreviewProvider | None = None) -> int:
    """Return the number of newly cached samples; provider injection keeps tests local."""
    created = seed_fairy_tale_voice_previews(provider=provider)
    print(f"Seeded {created} fairy-tale voice preview(s).")
    return created


if __name__ == "__main__":
    main()
