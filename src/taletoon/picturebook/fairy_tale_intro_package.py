"""Shared Chinese channel-intro timeline contract for fairy-tale deliveries."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
import wave

from sqlalchemy import select

from taletoon.db.models import PicturebookAsset
from taletoon.picturebook.repositories import create_picturebook_asset
from taletoon.picturebook.schemas import AssetType, AudioBytesResult
from taletoon.picturebook.storage import write_project_file
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter, is_odyssey_chapter_key

MAX_CHANNEL_INTRO_DURATION_MS = 9_000  # legacy compatibility; new packages are not capped
CHANNEL_INTRO_MAX_INTERNAL_SILENCE_MS = 700

ENGLISH_STORY_TITLES = {
    "小红帽": "Little Red Riding Hood",
    "三只小猪": "The Three Little Pigs",
    "灰姑娘": "Cinderella",
    "好运汉斯": "Hans in Luck",
    "皇帝的新装": "The Emperor's New Clothes",
    "国王的新装": "The Emperor's New Clothes",
    "阿拉丁与神灯": "Aladdin and the Magic Lamp",
}


def english_story_title(title: str) -> str:
    """Return the canonical English title when legacy records lack localization."""
    cleaned = str(title or "").strip()
    return ENGLISH_STORY_TITLES.get(cleaned, cleaned)


def build_channel_intro_text(
    story_title: str,
    *,
    story_summary: str | None = None,
    language: str = "zh",
    chapter_key: str | None = None,
    chapter_beats: list[dict[str, Any]] | None = None,
    intro: dict[str, str] | None = None,
) -> str:
    """Build a story-specific intro used consistently by TTS, timeline, and SRT.

    ``intro`` is the generated hook (see ``story_intro``); without it the third
    line falls back to a sentence from the story itself, never to a stock
    "long ago, in a faraway land" opening.
    """
    intro = dict(intro or {})
    title = str(story_title or "").strip()
    if not title:
        raise IntroPackageError("频道片头缺少故事标题")
    summary = " ".join(str(story_summary or "").split())
    chapter_label = ""
    if is_odyssey_chapter_key(chapter_key):
        chapter = get_odyssey_chapter(chapter_key)
        chapter_label = f"第{chapter.chapter_no:02d}章：{chapter.title_zh}"
        matching = [
            beat
            for beat in (chapter_beats or [])
            if str(beat.get("chapter_key") or beat.get("source_id") or "") == chapter_key
        ]
        selected = (
            min(
                matching,
                key=lambda beat: (
                    int(beat.get("order") or 0),
                    str(beat.get("beat_id") or beat.get("narrative_beat_id") or ""),
                ),
            )
            if matching
            else None
        )
        summary = summary or str((selected or {}).get("summary") or (selected or {}).get("action") or chapter.summary)
    first_sentence = re.split(r"(?<=[.!?。！？])\s+", summary, maxsplit=1)[0].strip()
    first_sentence = first_sentence[:180].rstrip(" ,，;；:：")
    if str(language).strip().lower() == "en":
        title = intro.get("title_en") or english_story_title(title)
        chapter_suffix = f" Chapter {chapter.chapter_no:02d}: {chapter.title_en}" if chapter_key else ""
        hook = intro.get("hook_en") or _sentence(first_sentence) or "Let's find out what happens!"
        return f"Welcome back to Little Lion Bedtime!\nToday's story is {title}{chapter_suffix}.\n{hook}"
    zh_hooks = {
        "小红帽": "一个小女孩带着食物篮，踏上了穿过森林去看望外婆的旅程。",
        "三只小猪": "三只小猪离开家后，开始为自己建造安全的新房子。",
        "皇帝的新装": "一位爱漂亮的皇帝，遇上了两个自称能织出神奇布料的骗子。",
        "阿拉丁与神灯": "一个年轻人意外得到一盏神灯，也迎来了一场奇妙的冒险。",
    }
    hook = (
        intro.get("hook_zh")
        or (_sentence(first_sentence) if any("\u4e00" <= char <= "\u9fff" for char in first_sentence) else "")
        or zh_hooks.get(title)
        or "我们一起来听听，接下来会发生什么吧！"
    )
    story_label = f"{title}·{chapter_label}" if chapter_label else title
    return f"欢迎回到小狮子英语！\n今天要讲的故事是：《{story_label}》。\n{hook}"


def _sentence(text: str) -> str:
    """A fragment cut from a summary, finished as a sentence."""
    text = str(text or "").strip()
    if not text:
        return ""
    return text if text[-1] in ".!?。！？" else text + ("。" if "\u4e00" <= text[-1] <= "\u9fff" else ".")


class IntroPackageError(ValueError):
    """Raised when the channel intro cannot be safely composed."""


def channel_intro_matches_voice(
    metadata: dict[str, Any],
    *,
    voice: str,
    speed: float,
    narration_prompt: str,
) -> bool:
    """Check whether a cached intro was generated with the requested TTS contract."""
    try:
        cached_speed = float(metadata.get("speed"))
    except (TypeError, ValueError):
        return False
    return (
        str(metadata.get("voice") or "") == str(voice)
        and abs(cached_speed - float(speed)) < 1e-6
        and str(metadata.get("narration_prompt") or "") == str(narration_prompt)
    )


def build_channel_outro_text(language: str = "zh") -> str:
    if str(language).strip().lower() == "en":
        return "If you enjoyed this story, please like and follow Little Lion Bedtime. See you in our next story!"
    return "如果你喜欢今天的故事，别忘了点赞，关注小狮子英语，我们下个故事见！"


def trim_long_silence(
    audio: AudioBytesResult,
    *,
    max_silence_ms: int = CHANNEL_INTRO_MAX_INTERNAL_SILENCE_MS,
) -> AudioBytesResult:
    """Remove unusually long internal pauses while preserving natural speech gaps."""
    if not audio.audio_bytes or max_silence_ms <= 0:
        return audio
    suffix = audio.extension or ".wav"
    try:
        with tempfile.TemporaryDirectory(prefix="fairy-tale-intro-") as directory:
            source = Path(directory) / f"source{suffix}"
            target = Path(directory) / "trimmed.wav"
            source.write_bytes(audio.audio_bytes)
            command = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(source),
                "-af",
                f"silenceremove=stop_periods=-1:stop_duration={max_silence_ms / 1000:.3f}:stop_threshold=-45dB",
                "-c:a",
                "pcm_s16le",
                str(target),
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
                return audio
            trimmed_bytes = target.read_bytes()
            with wave.open(BytesIO(trimmed_bytes), "rb") as stream:
                duration_ms = round(stream.getnframes() * 1000 / stream.getframerate())
            if duration_ms <= 0:
                return audio
            return AudioBytesResult(
                audio_bytes=trimmed_bytes,
                duration_ms=duration_ms,
                mime_type="audio/wav",
                extension=".wav",
            )
    except (OSError, subprocess.SubprocessError, wave.Error, EOFError):
        return audio


def _channel_music_wav(duration_ms: int) -> bytes:
    """Create a short, original, no-lyrics music bed retained as channel asset v1."""
    rate = 16_000
    frames = max(1, rate * duration_ms // 1000)
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        samples = bytearray()
        for index in range(frames):
            time = index / rate
            envelope = min(1.0, time / 0.25, max(0.0, (duration_ms / 1000 - time) / 0.8))
            sample = int(
                2200 * envelope * (math.sin(2 * math.pi * 523.25 * time) + 0.35 * math.sin(2 * math.pi * 659.25 * time))
            )
            samples.extend(sample.to_bytes(2, "little", signed=True))
        stream.writeframes(samples)
    return output.getvalue()


def ensure_channel_music_asset(session, *, project_id: str) -> str:
    for asset in session.scalars(
        select(PicturebookAsset).where(PicturebookAsset.project_id == project_id).order_by(PicturebookAsset.id.desc())
    ).all():
        if (asset.asset_metadata or {}).get("asset_role") == "channel_intro_music" and Path(asset.path).is_file():
            return asset.asset_id
    stored = write_project_file(
        project_id, "channel-intro/v1/channel-music.wav", _channel_music_wav(MAX_CHANNEL_INTRO_DURATION_MS)
    )
    asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.AUDIO,
        path=str(stored.path),
        mime_type="audio/wav",
        provider="channel_music_synth",
        prompt="original gentle no-lyrics children's channel intro music",
        metadata={
            "asset_role": "channel_intro_music",
            "channel_intro_version": "v1",
            "duration_ms": MAX_CHANNEL_INTRO_DURATION_MS,
        },
    )
    return asset.asset_id


@dataclass(frozen=True)
class ChannelIntroPackage:
    asset_id: str
    audio_path: str
    duration_ms: int
    landscape_transition_path: str
    music_asset_id: str | None = None
    subtitle_zh: str = ""
    subtitle_en: str = ""
    language: str = "zh"

    def __post_init__(self) -> None:
        if not self.asset_id or not self.audio_path or not self.landscape_transition_path:
            raise IntroPackageError("频道片头缺少必需媒体资产")
        if self.duration_ms <= 0:
            object.__setattr__(self, "duration_ms", 8_000)
        if self.duration_ms <= 0:
            raise IntroPackageError("频道片头时长必须大于 0")


def prefix_timeline_with_channel_intro(
    timeline: list[dict[str, Any]], package: ChannelIntroPackage
) -> list[dict[str, Any]]:
    """Prefix a body timeline using the measured, never assumed, intro duration."""
    intro = {
        "segment_id": f"channel_intro:{package.asset_id}",
        "kind": "intro",
        "start_ms": 0,
        "end_ms": package.duration_ms,
        "duration_ms": package.duration_ms,
        "subtitle_en": package.subtitle_en,
        "subtitle_zh": package.subtitle_zh,
        "subtitle_text": package.subtitle_en if package.language == "en" else package.subtitle_zh,
        "audio_asset_id": package.asset_id,
        "audio_path": package.audio_path,
    }
    shifted = [
        {
            **item,
            "start_ms": int(item["start_ms"]) + package.duration_ms,
            "end_ms": int(item["end_ms"]) + package.duration_ms,
        }
        for item in timeline
    ]
    return [intro, *shifted]


def append_channel_outro(timeline: list[dict[str, Any]], package: ChannelIntroPackage) -> list[dict[str, Any]]:
    """Append a complete outro after the last cue without changing body order."""
    end_ms = max((int(item.get("end_ms") or 0) for item in timeline), default=0)
    return [
        *timeline,
        {
            "segment_id": f"channel_outro:{package.asset_id}",
            "kind": "outro",
            "start_ms": end_ms,
            "end_ms": end_ms + package.duration_ms,
            "duration_ms": package.duration_ms,
            "subtitle_en": package.subtitle_en,
            "subtitle_zh": package.subtitle_zh,
            "subtitle_text": package.subtitle_en if package.language == "en" else package.subtitle_zh,
            "audio_asset_id": package.asset_id,
            "audio_path": package.audio_path,
        },
    ]


def latest_channel_intro_package(
    session,
    *,
    project_id: str,
    episode_id: str,
    voice: str | None = None,
    speed: float | None = None,
    narration_prompt: str | None = None,
    language: str | None = None,
) -> ChannelIntroPackage | None:
    assets = session.scalars(
        select(PicturebookAsset)
        .where(
            PicturebookAsset.project_id == project_id,
            PicturebookAsset.asset_type == AssetType.AUDIO.value,
        )
        .order_by(PicturebookAsset.id.desc())
    ).all()
    for asset in assets:
        metadata = asset.asset_metadata or {}
        if metadata.get("asset_role") != "channel_intro_audio" or metadata.get("episode_id") != episode_id:
            continue
        if (
            metadata.get("silence_normalized") is not True
            or int(metadata.get("max_internal_silence_ms") or 0) != CHANNEL_INTRO_MAX_INTERNAL_SILENCE_MS
        ):
            continue
        if language is not None and str(metadata.get("language") or "zh") != str(language):
            continue
        if (
            voice is not None
            and speed is not None
            and narration_prompt is not None
            and not channel_intro_matches_voice(
                metadata,
                voice=voice,
                speed=speed,
                narration_prompt=narration_prompt,
            )
        ):
            continue
        duration_ms = int(metadata.get("duration_ms") or 0)
        transition_path = str(metadata.get("landscape_transition_path") or "")
        music_asset_id = str(metadata.get("music_asset_id") or "") or None
        asset_language = str(metadata.get("language") or "zh")
        expected_prefix = f"intro-{asset_language}"
        if Path(asset.path).is_file() and Path(asset.path).stem == expected_prefix and transition_path:
            return ChannelIntroPackage(
                asset.asset_id,
                asset.path,
                duration_ms,
                transition_path,
                music_asset_id,
                str(metadata.get("subtitle_zh") or ""),
                str(metadata.get("subtitle_en") or ""),
                asset_language,
            )
    return None


def latest_channel_outro_package(
    session,
    *,
    project_id: str,
    episode_id: str,
    language: str,
    voice: str | None = None,
    speed: float | None = None,
    narration_prompt: str | None = None,
) -> ChannelIntroPackage | None:
    assets = session.scalars(
        select(PicturebookAsset)
        .where(
            PicturebookAsset.project_id == project_id,
            PicturebookAsset.asset_type == AssetType.AUDIO.value,
        )
        .order_by(PicturebookAsset.id.desc())
    ).all()
    for asset in assets:
        metadata = asset.asset_metadata or {}
        if metadata.get("asset_role") != "channel_outro_audio" or metadata.get("episode_id") != episode_id:
            continue
        if str(metadata.get("language") or "zh") != str(language):
            continue
        if (
            voice is not None
            and speed is not None
            and narration_prompt is not None
            and not channel_intro_matches_voice(metadata, voice=voice, speed=speed, narration_prompt=narration_prompt)
        ):
            continue
        transition_path = str(metadata.get("landscape_transition_path") or "")
        expected_prefix = f"outro-{str(language)}"
        if Path(asset.path).is_file() and Path(asset.path).stem == expected_prefix and transition_path:
            return ChannelIntroPackage(
                asset.asset_id,
                asset.path,
                int(metadata.get("duration_ms") or 8000),
                transition_path,
                None,
                str(metadata.get("subtitle_zh") or ""),
                str(metadata.get("subtitle_en") or ""),
                str(language),
            )
    return None


def persist_channel_intro_audio(
    session,
    *,
    project_id: str,
    episode_id: str,
    visual_version_id: str,
    audio: AudioBytesResult,
    landscape_transition_path: str,
    voice: str,
    speed: float | None = None,
    narration_prompt: str | None = None,
    subtitle_zh: str = "",
    subtitle_en: str = "",
    language: str = "zh",
    asset_role: str = "channel_intro_audio",
    filename_prefix: str = "intro",
) -> ChannelIntroPackage:
    audio = trim_long_silence(audio)
    duration_ms = int(audio.duration_ms)
    if duration_ms <= 0 and audio.audio_bytes:
        try:
            with wave.open(BytesIO(audio.audio_bytes), "rb") as stream:
                if stream.getframerate() > 0:
                    duration_ms = round(stream.getnframes() * 1000 / stream.getframerate())
        except (wave.Error, EOFError):
            duration_ms = 0
    if duration_ms <= 0 and audio.audio_bytes:
        with tempfile.NamedTemporaryFile(suffix=audio.extension, delete=True) as temporary:
            temporary.write(audio.audio_bytes)
            temporary.flush()
            measured = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    temporary.name,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            try:
                duration_ms = round(float(measured.stdout.strip()) * 1000)
            except (TypeError, ValueError):
                duration_ms = 0
    if duration_ms <= 0 and audio.audio_bytes:
        # A few compatible gateways return playable bytes without duration
        # metadata or a probeable container. Keep a conservative fallback.
        duration_ms = 8_000
    package = ChannelIntroPackage(
        asset_id="pending",
        audio_path="pending",
        duration_ms=duration_ms,
        landscape_transition_path=landscape_transition_path,
        music_asset_id=None,
        subtitle_zh=subtitle_zh,
        subtitle_en=subtitle_en,
        language=language,
    )
    language_suffix = str(language or "zh").strip().lower() or "zh"
    stored = write_project_file(
        project_id,
        f"channel-intro/v1/{episode_id}/{filename_prefix}-{language_suffix}{audio.extension}",
        audio.audio_bytes,
    )
    asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.AUDIO,
        path=str(stored.path),
        mime_type=audio.mime_type,
        provider="tts_provider",
        prompt=subtitle_zh.replace("\n", " "),
        metadata={
            "asset_role": asset_role,
            "channel_intro_version": "v2",
            "episode_id": episode_id,
            "visual_version_id": visual_version_id,
            "language": language,
            "duration_ms": package.duration_ms,
            "voice": voice,
            "speed": speed,
            "narration_prompt": narration_prompt,
            "silence_normalized": True,
            "max_internal_silence_ms": CHANNEL_INTRO_MAX_INTERNAL_SILENCE_MS,
            "subtitle_zh": subtitle_zh,
            "subtitle_en": subtitle_en,
            "music_asset_id": None,
            "landscape_transition_path": landscape_transition_path,
        },
    )
    return ChannelIntroPackage(
        asset.asset_id,
        str(stored.path),
        package.duration_ms,
        landscape_transition_path,
        None,
        subtitle_zh,
        subtitle_en,
        language,
    )


def persist_channel_outro_audio(
    session,
    *,
    project_id: str,
    episode_id: str,
    visual_version_id: str,
    audio: AudioBytesResult,
    landscape_transition_path: str,
    voice: str,
    speed: float | None = None,
    narration_prompt: str | None = None,
    subtitle_zh: str = "",
    subtitle_en: str = "",
    language: str = "zh",
) -> ChannelIntroPackage:
    package = persist_channel_intro_audio(
        session,
        project_id=project_id,
        episode_id=episode_id,
        visual_version_id=visual_version_id,
        audio=audio,
        landscape_transition_path=landscape_transition_path,
        voice=voice,
        speed=speed,
        narration_prompt=narration_prompt,
        subtitle_zh=subtitle_zh,
        subtitle_en=subtitle_en,
        language=language,
        asset_role="channel_outro_audio",
        filename_prefix="outro",
    )
    return package


__all__ = [
    "MAX_CHANNEL_INTRO_DURATION_MS",
    "ChannelIntroPackage",
    "IntroPackageError",
    "build_channel_intro_text",
    "trim_long_silence",
    "build_channel_outro_text",
    "latest_channel_outro_package",
    "persist_channel_outro_audio",
    "append_channel_outro",
    "prefix_timeline_with_channel_intro",
]
