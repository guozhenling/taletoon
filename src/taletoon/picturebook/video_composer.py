from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import wave

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    StoryEpisodeRecord,
)
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.comic_text_quality import validate_chinese_track
from taletoon.picturebook.fairy_tale_intro_package import (
    ChannelIntroPackage,
    append_channel_outro,
    latest_channel_intro_package,
    latest_channel_outro_package,
    prefix_timeline_with_channel_intro,
)
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.production_models import (
    PageTurnConfig,
    ProductionConfigSnapshot,
    normalize_delivery_config,
)
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
    get_picturebook_project,
    latest_asset,
    list_picturebook_pages,
)
from taletoon.picturebook.schemas import AssetType, PageStatus, ProjectStatus, VideoComposeSummary
from taletoon.picturebook.segment_frame import render_segment_frame
from taletoon.picturebook.storage import write_project_file, write_project_text
from taletoon.picturebook.tts_client import list_fairy_tale_variant_segments
from taletoon.workbench.types import ProgressCallback, null_progress

FfmpegRunner = Callable[[list[str]], None]


class PicturebookVideoError(RuntimeError):
    """Raised when static video composition cannot be completed."""


class SegmentRenderError(PicturebookVideoError):
    """Raised when one independently retryable segment cannot be rendered."""


SEGMENT_ENCODING = {
    "width": 1920,
    "height": 1080,
    "fps": 25,
    "video_codec": "libx264",
    "audio_codec": "aac",
    "pixel_format": "yuv420p",
    "audio_rate": 48000,
    "audio_channels": 2,
}
SEGMENT_RENDERER_VERSION = "fairy_tale_segment_media_external_srt_v1"
_PAGE_TURN_MIN_VISIBLE_HOLD_MS = 300
_FAIRY_TALE_SUBTITLE_STYLE_NAME = "fairy_tale_narration"
_FAIRY_TALE_SUBTITLE_FONT = "Kaiti SC"
_FAIRY_TALE_SUBTITLE_FONT_SIZE = 58
_FAIRY_TALE_SUBTITLE_OUTLINE = 5
_FAIRY_TALE_SUBTITLE_SHADOW = 2
_FAIRY_TALE_SUBTITLE_MARGIN_V = 92
_FAIRY_TALE_SUBTITLE_LINE_GAP = 12
_FAIRY_TALE_SUBTITLE_MAX_WIDTH = 1728
_FAIRY_TALE_SUBTITLE_FONT_PATHS = (
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
)


@dataclass(frozen=True)
class PageTurnComposeSummary:
    video_path: Path
    page_count: int
    segment_count: int
    transition_count: int
    hard_cut_count: int
    fallback_reasons: list[dict[str, str]]
    segment_manifest: list[dict[str, object]]


def _segment_encoding_hash(encoding: dict[str, object] | None = None) -> str:
    payload = json.dumps(
        {"encoding": encoding or SEGMENT_ENCODING, "renderer": SEGMENT_RENDERER_VERSION},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _segment_signature(segment: dict[str, object]) -> str:
    payload = {
        "segment_id": segment.get("segment_id"),
        "image_asset_id": segment.get("image_asset_id"),
        "audio_asset_id": segment.get("audio_asset_id"),
        "crop_rect": segment.get("crop_rect"),
        "layout_template": segment.get("layout_template"),
        "duration_ms": segment.get("duration_ms"),
        "encoding_hash": segment.get("encoding_hash") or _segment_encoding_hash(),
        "audio_mix": segment.get("audio_mix") or {},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def segment_ffmpeg_command(
    frame_path: Path,
    audio_path: Path,
    output_path: Path,
    *,
    duration_ms: int,
    voice_volume: float = 1.0,
    bgm_path: Path | None = None,
    bgm_volume: float = 0.18,
) -> list[str]:
    duration = max(0.3, duration_ms / 1000)
    command = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(SEGMENT_ENCODING["fps"]),
        "-t",
        f"{duration:.3f}",
        "-i",
        str(frame_path.resolve()),
        "-i",
        str(audio_path.resolve()),
    ]
    audio_map = "1:a:0"
    if bgm_path is not None:
        command.extend(["-stream_loop", "-1", "-i", str(bgm_path.resolve())])
        audio_filter = (
            f"[1:a]volume={voice_volume},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[voice];"
            f"[2:a]volume={bgm_volume},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[bgm];"
            "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0[audio]"
        )
        command.extend(["-filter_complex", audio_filter])
        audio_map = "[audio]"
    elif voice_volume != 1.0:
        command.extend(
            [
                "-filter_complex",
                f"[1:a]volume={voice_volume},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[audio]",
            ]
        )
        audio_map = "[audio]"
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            audio_map,
            "-t",
            f"{duration:.3f}",
            "-vf",
            f"scale={SEGMENT_ENCODING['width']}:{SEGMENT_ENCODING['height']},format={SEGMENT_ENCODING['pixel_format']}",
            "-r",
            str(SEGMENT_ENCODING["fps"]),
            "-c:v",
            str(SEGMENT_ENCODING["video_codec"]),
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-c:a",
            str(SEGMENT_ENCODING["audio_codec"]),
            "-ar",
            str(SEGMENT_ENCODING["audio_rate"]),
            "-ac",
            str(SEGMENT_ENCODING["audio_channels"]),
            "-pix_fmt",
            str(SEGMENT_ENCODING["pixel_format"]),
            str(output_path.resolve()),
        ]
    )
    return command


def build_segment_manifest(timeline: list[dict[str, object]]) -> list[dict[str, object]]:
    manifest: list[dict[str, object]] = []
    seen_segments: set[str] = set()
    seen_audio: set[str] = set()
    encoding_hash = _segment_encoding_hash()
    for sequence_no, item in enumerate(timeline, start=1):
        segment_id = str(item.get("segment_id") or "")
        audio_asset_id = str(item.get("audio_asset_id") or "")
        if not segment_id or segment_id in seen_segments:
            raise SegmentRenderError(f"分镜 ID 重复或为空: {segment_id}")
        if not audio_asset_id:
            raise SegmentRenderError(f"分镜 {segment_id} 缺少音频资产")
        if audio_asset_id in seen_audio and not bool(item.get("intentional_repeat")):
            raise SegmentRenderError(f"音频资产被多个分镜复用: {audio_asset_id}")
        seen_segments.add(segment_id)
        seen_audio.add(audio_asset_id)
        manifest.append(
            {
                **item,
                "sequence_no": sequence_no,
                "encoding": dict(SEGMENT_ENCODING),
                "encoding_hash": encoding_hash,
                "signature": _segment_signature({**item, "encoding_hash": encoding_hash}),
                "status": "pending",
            }
        )
    return manifest


def validate_segment_encoding(records: list[dict[str, object]]) -> None:
    hashes = {str(record.get("encoding_hash") or "") for record in records}
    if len(hashes) != 1 or "" in hashes:
        raise SegmentRenderError("分段编码规格不一致")


def validate_segment_manifest(records: list[dict[str, object]]) -> None:
    if not records:
        raise SegmentRenderError("分段 manifest 为空")
    ordered = sorted(records, key=lambda item: int(item.get("sequence_no", 0)))
    expected_start = 0
    seen_audio: set[str] = set()
    seen_segments: set[str] = set()
    for expected_sequence, record in enumerate(ordered, start=1):
        segment_id = str(record.get("segment_id") or "")
        audio_asset_id = str(record.get("audio_asset_id") or "")
        start_ms = int(record.get("start_ms") or 0)
        end_ms = int(record.get("end_ms") or 0)
        if int(record.get("sequence_no", 0)) != expected_sequence:
            raise SegmentRenderError("分段序号不连续")
        if not segment_id or segment_id in seen_segments:
            raise SegmentRenderError("分段 ID 重复或为空")
        if start_ms != expected_start:
            raise SegmentRenderError("时间轴存在空隙或倒退")
        if end_ms <= start_ms:
            raise SegmentRenderError(f"segment {segment_id} 时长无效")
        if audio_asset_id in seen_audio and not bool(record.get("intentional_repeat")):
            raise SegmentRenderError(f"音频资产被多个分镜复用: {audio_asset_id}")
        if record.get("video_path") and not Path(str(record["video_path"])).exists():
            raise SegmentRenderError(f"segment {segment_id} 视频片段缺失")
        seen_segments.add(segment_id)
        seen_audio.add(audio_asset_id)
        expected_start = end_ms


def render_video_segment(
    segment: dict[str, object],
    *,
    frame_path: Path,
    output_path: Path,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> dict[str, object]:
    sidecar_path = output_path.with_suffix(".json")
    expected_signature = str(segment.get("signature") or _segment_signature(segment))
    if output_path.exists() and output_path.stat().st_size > 0:
        sidecar: dict[str, object] = {}
        if sidecar_path.exists():
            try:
                loaded = json.loads(sidecar_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    sidecar = loaded
            except (OSError, json.JSONDecodeError):
                sidecar = {}
        if sidecar.get("renderer") == SEGMENT_RENDERER_VERSION and sidecar.get("signature") == expected_signature:
            return {**segment, "video_path": str(output_path), "status": "reused", "signature": expected_signature}
    runner = ffmpeg_runner or _run_ffmpeg
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = segment_ffmpeg_command(
        frame_path,
        Path(str(segment["audio_path"])),
        output_path,
        duration_ms=int(segment["duration_ms"]),
        voice_volume=float((segment.get("audio_mix") or {}).get("voice_volume", 1.0)),
        bgm_path=(Path(str(segment["bgm_path"])) if segment.get("bgm_path") else None),
        bgm_volume=float((segment.get("audio_mix") or {}).get("bgm_volume") or 0.18),
    )
    try:
        runner(command)
    except Exception as exc:
        raise SegmentRenderError(f"segment {segment['segment_id']} 渲染失败: {exc}") from exc
    if not output_path.exists() or output_path.stat().st_size <= 0:
        raise SegmentRenderError(f"segment {segment['segment_id']} 输出文件为空")
    sidecar_path.write_text(
        json.dumps(
            {"renderer": SEGMENT_RENDERER_VERSION, "signature": expected_signature},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return {**segment, "video_path": str(output_path), "status": "generated", "signature": expected_signature}


def concat_video_segments(
    records: list[dict[str, object]],
    *,
    output_path: Path,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> Path:
    if not records:
        raise SegmentRenderError("没有可拼接的分镜片段")
    validate_segment_encoding(records)
    ordered = sorted(records, key=lambda item: int(item.get("sequence_no", 0)))
    if [int(item.get("sequence_no", 0)) for item in ordered] != list(range(1, len(ordered) + 1)):
        raise SegmentRenderError("分镜序号不连续，无法拼接")
    manifest_path = output_path.parent / "segments.txt"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    def concat_entry(item: dict[str, object]) -> str:
        path = str(Path(str(item["video_path"])).resolve()).replace("'", "'\\''")
        return f"file '{path}'\n"

    manifest_path.write_text(
        "".join(concat_entry(item) for item in ordered),
        encoding="utf-8",
    )
    command = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(manifest_path.resolve()),
        "-c",
        "copy",
        str(output_path.resolve()),
    ]
    (ffmpeg_runner or _run_ffmpeg)(command)
    if not output_path.exists() or output_path.stat().st_size <= 0:
        raise SegmentRenderError("最终视频输出文件为空")
    return output_path


def compose_page_turn_video(
    records: list[dict[str, object]],
    *,
    output_path: Path,
    page_turn: PageTurnConfig,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> PageTurnComposeSummary:
    """Compose adjacent narration segments while keeping the audio timeline intact."""
    if not records:
        raise SegmentRenderError("没有可合成的分镜片段")
    validate_segment_encoding(records)
    segment_manifest = _page_turn_segment_manifest(records)
    segment_paths = [Path(str(item["video_path"])) for item in segment_manifest]
    segment_durations_ms = [int(item["duration_ms"]) for item in segment_manifest]
    transitions, fallback_reasons = _plan_page_turn_transitions(segment_manifest, page_turn.duration_ms)
    if len(segment_paths) == 1:
        shutil.copyfile(segment_paths[0], output_path)
    else:
        filter_parts, video_label, audio_label = _page_turn_filter_graph(segment_durations_ms, transitions, page_turn)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        (ffmpeg_runner or _run_ffmpeg)(
            _page_turn_ffmpeg_command(segment_paths, filter_parts, video_label, audio_label, output_path)
        )
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise SegmentRenderError("分镜翻页合成输出文件为空")
    return PageTurnComposeSummary(
        video_path=output_path,
        page_count=len({str(item["page_id"]) for item in segment_manifest}),
        segment_count=len(segment_paths),
        transition_count=sum(transitions),
        hard_cut_count=len(transitions) - sum(transitions),
        fallback_reasons=fallback_reasons,
        segment_manifest=segment_manifest,
    )


def _page_turn_segment_manifest(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """Validate the segments are consecutive, page-bound and renderable; return them in order."""
    ordered = sorted(records, key=lambda item: int(item.get("sequence_no", 0)))
    if [int(item.get("sequence_no", 0)) for item in ordered] != list(range(1, len(ordered) + 1)):
        raise SegmentRenderError("分镜序号不连续，无法按分镜合成")
    manifest: list[dict[str, object]] = []
    for record in ordered:
        page_id = str(record.get("page_id") or record.get("comic_page_id") or "")
        segment_id = str(record.get("segment_id") or "")
        video_path = Path(str(record.get("video_path") or ""))
        duration_ms = int(record.get("duration_ms") or 0)
        if not page_id:
            raise SegmentRenderError(f"分镜 {segment_id or '未知'} 缺少 page_id")
        if not segment_id or not video_path.is_file() or duration_ms <= 0:
            raise SegmentRenderError(f"分镜 {segment_id or '未知'} 缺少可合成视频或有效时长")
        manifest.append(
            {
                "unit_type": "segment",
                "segment_id": segment_id,
                "source_segment_id": str(record.get("source_segment_id") or segment_id),
                "page_id": page_id,
                "sequence_no": int(record["sequence_no"]),
                "duration_ms": duration_ms,
                "video_path": str(video_path),
            }
        )
    return manifest


def _plan_page_turn_transitions(
    segment_manifest: list[dict[str, object]], duration_ms: int
) -> tuple[list[bool], list[dict[str, str]]]:
    """A page turn needs both neighbours to outlast it plus a visible hold; otherwise hard-cut.

    Records the chosen transition on each manifest entry.
    """
    safe_duration_ms = duration_ms + _PAGE_TURN_MIN_VISIBLE_HOLD_MS
    transitions: list[bool] = []
    fallback_reasons: list[dict[str, str]] = []
    for current, following in zip(segment_manifest, segment_manifest[1:], strict=False):
        can_transition = int(current["duration_ms"]) >= safe_duration_ms and int(following["duration_ms"]) >= (
            safe_duration_ms
        )
        transitions.append(can_transition)
        if can_transition:
            current["transition_to"] = {
                "segment_id": str(following["segment_id"]),
                "kind": "page_turn",
                "duration_ms": duration_ms,
            }
        else:
            reason = {
                "from_segment_id": str(current["segment_id"]),
                "to_segment_id": str(following["segment_id"]),
                "reason": "source_segment_too_short",
            }
            fallback_reasons.append(reason)
            current["transition_to"] = {**reason, "kind": "hard_cut"}
    return transitions, fallback_reasons


def _page_turn_filter_graph(
    segment_durations_ms: list[int], transitions: list[bool], page_turn: PageTurnConfig
) -> tuple[list[str], str, str]:
    """Build the ffmpeg filter graph; returns (filter parts, final video label, final audio label)."""
    filter_parts, video_label = _page_turn_video_filters(segment_durations_ms, transitions, page_turn.duration_ms)
    audio_inputs = "".join(f"[{index}:a]" for index in range(len(segment_durations_ms)))
    filter_parts.append(f"{audio_inputs}concat=n={len(segment_durations_ms)}:v=0:a=1[body_audio]")
    audio_label = "body_audio"
    if page_turn.sound_enabled and any(transitions):
        filter_parts.extend(_page_turn_sound_filters(segment_durations_ms, transitions, page_turn.sound_volume))
        audio_label = "page_turn_audio"
    return filter_parts, video_label, audio_label


def _page_turn_video_filters(
    segment_durations_ms: list[int], transitions: list[bool], duration_ms: int
) -> tuple[list[str], str]:
    filter_parts: list[str] = []
    page_labels: list[str] = []
    for index in range(len(segment_durations_ms)):
        label = f"segment{index}"
        if index < len(transitions) and transitions[index]:
            # Freeze the outgoing page so the wipe does not eat into its narration.
            filter_parts.append(
                f"[{index}:v]setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={duration_ms / 1000:.3f}[{label}]"
            )
        else:
            filter_parts.append(f"[{index}:v]setpts=PTS-STARTPTS[{label}]")
        page_labels.append(label)
    current_label = page_labels[0]
    elapsed_ms = segment_durations_ms[0]
    for index, applies in enumerate(transitions, start=1):
        next_label = page_labels[index]
        output_label = f"joined{index}"
        if applies:
            filter_parts.append(
                f"[{current_label}][{next_label}]xfade=transition=wipeleft:"
                f"duration={duration_ms / 1000:.3f}:offset={elapsed_ms / 1000:.3f}[{output_label}]"
            )
        else:
            filter_parts.append(f"[{current_label}][{next_label}]concat=n=2:v=1:a=0[{output_label}]")
        current_label = output_label
        elapsed_ms += segment_durations_ms[index]
    return filter_parts, current_label


def _page_turn_sound_filters(segment_durations_ms: list[int], transitions: list[bool], volume: float) -> list[str]:
    """A short filtered pink-noise rustle at each page turn, mixed under the narration."""
    filter_parts: list[str] = []
    sound_labels: list[str] = []
    elapsed_ms = segment_durations_ms[0]
    for index, applies in enumerate(transitions):
        if applies:
            label = f"turn_sound{index}"
            delay = max(0, elapsed_ms)
            filter_parts.append(
                f"anoisesrc=color=pink:sample_rate={SEGMENT_ENCODING['audio_rate']}:d=0.10,"
                f"highpass=f=600,lowpass=f=3400,volume={volume:.3f},"
                f"adelay={delay}|{delay}[{label}]"
            )
            sound_labels.append(label)
        elapsed_ms += segment_durations_ms[index + 1]
    mixed_inputs = "".join(f"[{label}]" for label in ["body_audio", *sound_labels])
    filter_parts.append(
        f"{mixed_inputs}amix=inputs={len(sound_labels) + 1}:duration=first:dropout_transition=0[page_turn_audio]"
    )
    return filter_parts


def _page_turn_ffmpeg_command(
    segment_paths: list[Path], filter_parts: list[str], video_label: str, audio_label: str, output_path: Path
) -> list[str]:
    command = ["ffmpeg", "-y"]
    for segment_path in segment_paths:
        command.extend(["-i", str(segment_path.resolve())])
    command.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            f"[{video_label}]",
            "-map",
            f"[{audio_label}]",
            "-r",
            str(SEGMENT_ENCODING["fps"]),
            "-c:v",
            str(SEGMENT_ENCODING["video_codec"]),
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-c:a",
            str(SEGMENT_ENCODING["audio_codec"]),
            "-ar",
            str(SEGMENT_ENCODING["audio_rate"]),
            "-ac",
            str(SEGMENT_ENCODING["audio_channels"]),
            "-pix_fmt",
            str(SEGMENT_ENCODING["pixel_format"]),
            str(output_path.resolve()),
        ]
    )
    return command


def _render_channel_intro_segment(
    package: ChannelIntroPackage,
    *,
    output_path: Path,
    ffmpeg_runner: FfmpegRunner,
    music_path: Path | None = None,
) -> Path:
    cover_path = Path(package.landscape_transition_path)
    audio_path = Path(package.audio_path)
    if not cover_path.is_file() or not audio_path.is_file():
        raise PicturebookVideoError("频道片头封面或配音文件缺失")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration = package.duration_ms / 1000
    command = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(SEGMENT_ENCODING["fps"]),
        "-t",
        f"{duration:.3f}",
        "-i",
        str(cover_path.resolve()),
        "-i",
        str(audio_path.resolve()),
    ]
    audio_map = "1:a:0"
    if music_path is not None:
        if not music_path.is_file():
            raise PicturebookVideoError("频道片头音乐资产缺失")
        command.extend(["-stream_loop", "-1", "-i", str(music_path.resolve())])
        command.extend(
            [
                "-filter_complex",
                f"[1:a]volume=1.0,atrim=0:{duration:.3f}[voice];[2:a]volume=0.13,atrim=0:{duration:.3f},afade=t=out:st={max(0.0, duration - 0.7):.3f}:d=0.7[music];[voice][music]amix=inputs=2:duration=first:dropout_transition=0[audio]",
            ]
        )
        audio_map = "[audio]"
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            audio_map,
            "-vf",
            f"scale={SEGMENT_ENCODING['width']}:{SEGMENT_ENCODING['height']},format={SEGMENT_ENCODING['pixel_format']}",
            "-t",
            f"{duration:.3f}",
            "-r",
            str(SEGMENT_ENCODING["fps"]),
            "-c:v",
            str(SEGMENT_ENCODING["video_codec"]),
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-c:a",
            str(SEGMENT_ENCODING["audio_codec"]),
            "-ar",
            str(SEGMENT_ENCODING["audio_rate"]),
            "-ac",
            str(SEGMENT_ENCODING["audio_channels"]),
            "-pix_fmt",
            str(SEGMENT_ENCODING["pixel_format"]),
            str(output_path.resolve()),
        ]
    )
    ffmpeg_runner(command)
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise PicturebookVideoError("频道片头视频输出为空")
    return output_path


def _target_video_size(aspect_ratio: str | None) -> tuple[int, int]:
    if aspect_ratio == "1:1":
        return (1080, 1080)
    if aspect_ratio == "16:9":
        return (1920, 1080)
    return (1080, 1920)


def _motion_profile(project) -> str:
    if getattr(project, "generation_mode", None) == "story_narrative_v1":
        return "storybook_gentle"
    return "static"


def _video_fps(motion_profile: str) -> int:
    if motion_profile == "storybook_gentle":
        return 30
    return 25


def _build_video_filter(
    *,
    image_input_index: int,
    page_no: int,
    width: int,
    height: int,
    duration_ms: int,
    motion_profile: str,
) -> str:
    base = (
        f"[{image_input_index}:v]"
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=white,"
        "setsar=1"
    )
    if motion_profile == "storybook_gentle":
        frame_count = max(1, math.ceil(duration_ms / 1000 * 30))
        fade_out_start = max(duration_ms / 1000 - 0.15, 0)
        return (
            f"{base},zoompan="
            f"z='min(zoom+0.0006,1.05)':"
            f"x='iw*0.01':"
            f"y='ih*0.01':"
            f"d={frame_count}:"
            f"s={width}x{height}:"
            "fps=30,"
            "fade=t=in:st=0:d=0.15,"
            f"fade=t=out:st={fade_out_start:.3f}:d=0.15,"
            f"format=yuv420p[v{page_no}]"
        )
    return f"{base},fps=25,format=yuv420p[v{page_no}]"


def build_srt(pages) -> str:
    cursor_ms = 0
    blocks: list[str] = []
    for index, page in enumerate(pages, start=1):
        duration = page.duration_ms or 3000
        start = _srt_time(cursor_ms)
        end = _srt_time(cursor_ms + duration)
        lines = [str(page.english_sentence or "").strip()]
        chinese = str(getattr(page, "chinese_gloss", "") or "").strip()
        if chinese:
            lines.append(chinese)
        caption = "\n".join(lines)
        blocks.append(f"{index}\n{start} --> {end}\n{caption}\n")
        cursor_ms += duration
    return "\n".join(blocks)


def _srt_time(ms: int) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, milli = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milli:03d}"


def _run_ffmpeg(cmd: list[str]) -> None:
    if shutil.which("ffmpeg") is None:
        raise PicturebookVideoError("未安装 ffmpeg，无法合成短视频。请安装 ffmpeg 后重试。")
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except subprocess.CalledProcessError as exc:
        stderr = _decode_process_output(exc.stderr)
        stdout = _decode_process_output(exc.stdout)
        if exc.returncode < 0:
            detail = f"进程收到信号 {-exc.returncode}"
        else:
            detail = (stderr or stdout or f"退出码 {exc.returncode}")[-4000:]
        raise PicturebookVideoError(f"ffmpeg 合成失败：{detail}") from exc


def _decode_process_output(output: bytes | str | None) -> str:
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace").strip()
    return output.strip()


def _probe_audio_duration_ms(path: Path) -> int | None:
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wav_file:
                frames = wav_file.getnframes()
                frame_rate = wav_file.getframerate()
                if frame_rate > 0:
                    return max(1, round(frames / frame_rate * 1000))
        except (EOFError, wave.Error, OSError):
            pass
    if shutil.which("ffprobe") is None:
        return None
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        duration = float(json.loads(result.stdout)["format"]["duration"])
        return max(1, round(duration * 1000))
    except (subprocess.CalledProcessError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def compose_picturebook_video(
    session,
    *,
    project_id: str,
    subtitle_mode: str = "english_only",
    bgm_asset_path: str | None = None,
    voice_volume: float = 1.0,
    bgm_volume: float = 0.18,
    ffmpeg_runner: FfmpegRunner | None = None,
    progress: ProgressCallback | None = None,
    page_ids: list[str] | None = None,
    output_relative_dir: str | None = None,
) -> VideoComposeSummary:
    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    pages = list_picturebook_pages(session, project_id)
    if not pages:
        raise ValueError("绘本项目还没有分页脚本，请先生成分镜。")
    # Episode-scoped production: only compose the pages belonging to this episode.
    if page_ids:
        wanted = set(page_ids)
        pages = [page for page in pages if page.page_id in wanted]
        if not pages:
            raise ValueError("指定的集没有可合成的页面")
    progress = progress or null_progress
    target_width, target_height = _target_video_size(project.aspect_ratio)
    motion_profile = _motion_profile(project)
    fps = _video_fps(motion_profile)

    progress("analyzing", "info", "正在生成绘本字幕文件", {"project_id": project_id, "pages": len(pages)})
    prefix = output_relative_dir.strip("/") if output_relative_dir else ""
    subtitle_relative_path = f"{prefix}/subtitles/subtitles.srt" if prefix else "subtitles/subtitles.srt"
    subtitle = write_project_text(project_id, subtitle_relative_path, build_srt(pages))
    subtitle_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.SUBTITLE,
        path=str(subtitle.path),
        mime_type="text/plain",
        metadata={"subtitle_mode": subtitle_mode},
    )
    manifest_lines: list[str] = []
    audio_manifest_lines: list[str] = []
    total_duration_ms = 0
    page_timings: list[dict[str, int]] = []
    ffmpeg_inputs: list[str] = []
    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for page in pages:
        image_asset = latest_asset(
            session,
            project_id=project_id,
            page_id=page.page_id,
            asset_type=AssetType.IMAGE_WITH_TEXT,
        )
        if image_asset is None:
            raise PicturebookVideoError(f"第 {page.page_no} 页缺少字幕图，请先生成图片。")
        audio_asset = latest_asset(
            session,
            project_id=project_id,
            page_id=page.page_id,
            asset_type=AssetType.AUDIO,
        )
        if audio_asset is None:
            raise PicturebookVideoError(f"第 {page.page_no} 页缺少英文配音，请先生成配音。")
        image_path = Path(image_asset.path).resolve()
        audio_path = Path(audio_asset.path).resolve()
        duration_ms = _probe_audio_duration_ms(audio_path) or page.duration_ms or 3000
        page.duration_ms = duration_ms
        page_timings.append(
            {
                "page_no": page.page_no,
                "start_ms": total_duration_ms,
                "duration_ms": duration_ms,
                "end_ms": total_duration_ms + duration_ms,
            }
        )
        total_duration_ms += duration_ms
        manifest_lines.append(f"file '{image_path}'")
        manifest_lines.append(f"duration {duration_ms / 1000:.3f}")
        audio_manifest_lines.append(f"file '{audio_path}'")
        image_input_index = len(concat_inputs) * 2
        audio_input_index = image_input_index + 1
        if motion_profile == "storybook_gentle":
            # zoompan expands one input frame to the requested frame count;
            # looping the still image would multiply the page duration.
            ffmpeg_inputs.extend(["-framerate", "1", "-i", str(image_path)])
        else:
            ffmpeg_inputs.extend(
                ["-framerate", "1", "-loop", "1", "-t", f"{duration_ms / 1000:.3f}", "-i", str(image_path)]
            )
        ffmpeg_inputs.extend(["-i", str(audio_path)])
        filter_parts.append(
            _build_video_filter(
                image_input_index=image_input_index,
                page_no=page.page_no,
                width=target_width,
                height=target_height,
                duration_ms=duration_ms,
                motion_profile=motion_profile,
            )
        )
        concat_inputs.append(f"[v{page.page_no}][{audio_input_index}:a]")
    bgm_path: Path | None = None
    bgm_input_index: int | None = None
    bgm_applied = False
    if bgm_asset_path:
        bgm_path = Path(bgm_asset_path).resolve()
        if bgm_path.exists():
            bgm_input_index = len(concat_inputs) * 2
            ffmpeg_inputs.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
            bgm_applied = True
        else:
            progress(
                "analyzing",
                "warning",
                "BGM 文件不存在，继续使用原始配音合成视频",
                {"project_id": project_id, "bgm_asset_path": str(bgm_path)},
            )
            bgm_path = None
    video_relative_dir = f"{prefix}/video" if prefix else "video"
    write_project_text(project_id, f"{video_relative_dir}/concat.txt", "\n".join(manifest_lines) + "\n")
    write_project_text(project_id, f"{video_relative_dir}/audio-concat.txt", "\n".join(audio_manifest_lines) + "\n")
    video_path = Path("outputs") / "picturebooks" / project_id / video_relative_dir / "final.mp4"
    runner = ffmpeg_runner or _run_ffmpeg
    concat_filter = f"{''.join(concat_inputs)}concat=n={len(pages)}:v=1:a=1[v][voice]"
    if bgm_applied and bgm_path is not None and bgm_input_index is not None:
        duration_seconds = max(total_duration_ms / 1000, 0.1)
        fade_out_start = max(duration_seconds - 0.5, 0)
        audio_filters = [
            concat_filter,
            f"[voice]volume={voice_volume},aformat=channel_layouts=stereo[voice_stereo]",
            (
                f"[{bgm_input_index}:a]volume={bgm_volume},atrim=0:{duration_seconds:.3f},"
                f"afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_start:.3f}:d=0.5,"
                "aformat=channel_layouts=stereo[bgm]"
            ),
            "[voice_stereo][bgm]amix=inputs=2:duration=first:dropout_transition=0[a]",
        ]
    else:
        audio_filters = [f"{''.join(concat_inputs)}concat=n={len(pages)}:v=1:a=1[v][a]"]
    filter_complex = ";".join(filter_parts + audio_filters)
    cmd = [
        "ffmpeg",
        "-y",
        *ffmpeg_inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-pix_fmt",
        "yuv420p",
        str(video_path),
    ]
    progress("analyzing", "info", "正在调用 ffmpeg 合成静态绘本短视频", {"project_id": project_id})
    runner(cmd)
    if not video_path.exists():
        video_path.parent.mkdir(parents=True, exist_ok=True)
        video_path.write_bytes(b"")
    asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.VIDEO,
        path=str(video_path),
        mime_type="video/mp4",
        provider="ffmpeg",
        metadata={
            "command": cmd,
            "bgm_asset_path": str(bgm_path) if bgm_path else None,
            "bgm_applied": bgm_applied,
            "voice_volume": voice_volume,
            "bgm_volume": bgm_volume if bgm_applied else None,
            "audio_duration_ms": total_duration_ms,
            "motion_profile": motion_profile,
            "page_timings": page_timings,
            "fps": fps,
            "resolution": {"width": target_width, "height": target_height},
        },
    )
    for page in pages:
        page.status = PageStatus.VIDEO_READY.value
    project.status = ProjectStatus.VIDEO_READY.value
    project.final_video_path = str(video_path)
    session.flush()
    progress("analyzing", "success", "绘本短视频已合成", {"project_id": project_id, "video_path": str(video_path)})
    return VideoComposeSummary(
        project_id=project_id,
        video_path=str(video_path),
        subtitle_path=str(subtitle.path),
        duration_ms=total_duration_ms,
        asset_ids=[subtitle_asset.asset_id, asset.asset_id],
    )


def _coerce_variant_snapshot(
    language: str,
    config_snapshot: ProductionConfigSnapshot | dict,
) -> ProductionConfigSnapshot:
    if isinstance(config_snapshot, ProductionConfigSnapshot):
        return config_snapshot
    return normalize_delivery_config(language, config_snapshot)


def _require_variant(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
) -> PicturebookDeliveryVariant:
    variant = session.execute(
        select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == delivery_variant_id)
    ).scalar_one_or_none()
    if variant is None or variant.project_id != project_id:
        raise ValueError("delivery variant 不存在")
    return variant


def _variant_timeline(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
    require_image_assets: bool = False,
) -> tuple[int, str, str, list[dict[str, object]]]:
    episode = session.execute(
        select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == episode_id)
    ).scalar_one()
    segments = list_fairy_tale_variant_segments(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
        episode_id=episode_id,
    )
    timeline: list[dict[str, object]] = []
    cursor_ms = 0
    for segment in segments:
        audio_asset = segment.get("audio_asset")
        if audio_asset is None or not segment.get("audio_path"):
            raise ValueError(f"segment {segment['segment_id']} 缺少当前交付版本音频")
        page = session.execute(
            select(FairyTaleComicPage).where(FairyTaleComicPage.comic_page_id == segment["page_id"])
        ).scalar_one()
        panel = session.execute(
            select(FairyTaleComicPanel).where(FairyTaleComicPanel.panel_id == segment["panel_id"])
        ).scalar_one()
        image_asset = None
        if page.image_asset_id:
            image_asset = session.execute(
                select(PicturebookAsset).where(PicturebookAsset.asset_id == page.image_asset_id)
            ).scalar_one_or_none()
        if require_image_assets and image_asset is None:
            raise ValueError(f"comic page {page.comic_page_id} 缺少共享图片资产")
        duration_ms = int(segment.get("duration_ms") or (audio_asset.asset_metadata or {}).get("duration_ms") or 0)
        if duration_ms <= 0:
            raise ValueError(f"segment {segment['segment_id']} 缺少有效时长")
        source_segment = segment.get("source_segment")
        timeline.append(
            {
                "segment_id": str(segment["segment_id"]),
                "source_segment_id": str(segment["source_segment_id"]),
                "page_id": str(segment["page_id"]),
                "page_no": int(segment["page_no"]),
                "episode_id": str(segment["episode_id"]),
                "image_asset_id": image_asset.asset_id if image_asset is not None else None,
                "image_path": image_asset.path if image_asset is not None else None,
                "audio_asset_id": audio_asset.asset_id,
                "audio_path": str(segment["audio_path"]),
                "panel_id": str(segment["panel_id"]),
                "crop_rect": dict(panel.crop_rect_json or {}),
                "layout_template": str(page.layout_template),
                "intentional_repeat": bool(getattr(segment.get("source_segment"), "intentional_repeat", False)),
                "subtitle_text": str(segment["subtitle_text"]),
                "subtitle_en": str(getattr(source_segment, "subtitle_en", "") or ""),
                "subtitle_zh": str(getattr(source_segment, "subtitle_zh", "") or ""),
                "language": str(segment["language"]),
                "start_ms": cursor_ms,
                "end_ms": cursor_ms + duration_ms,
                "duration_ms": duration_ms,
            }
        )
        cursor_ms += duration_ms
    if not timeline:
        raise ValueError(f"episode {episode_id} 没有可合成片段")
    first = segments[0]
    return episode.episode_no, str(first["adaptation_id"]), str(first["visual_version_id"]), timeline


def _build_variant_srt(timeline: list[dict[str, object]], *, language: str, subtitle_mode: str | None = None) -> str:
    cues: list[str] = []
    for index, item in enumerate(timeline, start=1):
        if item.get("kind") in {"intro", "outro"}:
            if language == "en" and subtitle_mode == "en_only":
                caption = str(item.get("subtitle_en") or item.get("subtitle_text") or "").strip()
            else:
                caption = str(
                    item.get("subtitle_zh") or item.get("subtitle_en") or item.get("subtitle_text") or ""
                ).strip()
            if not caption:
                raise ValueError(f"{item.get('kind')} 缺少字幕文本")
        elif language == "en" and subtitle_mode == "en_only":
            caption = str(item.get("subtitle_en") or "").strip()
            if not caption:
                raise ValueError(f"segment {item['segment_id']} 缺少纯英文 SRT 文本")
        elif language == "en":
            english = str(item.get("subtitle_en") or "").strip()
            chinese = str(item.get("subtitle_zh") or "").strip()
            if not english or not chinese:
                raise ValueError(f"segment {item['segment_id']} 缺少英文双语 SRT 所需文本")
            caption = f"{english}\n{chinese}"
        elif language == "zh":
            caption = validate_chinese_track(
                str(item.get("subtitle_text") or ""),
                field_name=f"segment {item['segment_id']} 中文 SRT 文本",
            )
        else:
            raise ValueError(f"不支持的字幕交付语言: {language}")
        cues.append(f"{index}\n{_srt_time(int(item['start_ms']))} --> {_srt_time(int(item['end_ms']))}\n{caption}\n")
    return "\n".join(cues)


def _ass_time(ms: int) -> str:
    centiseconds = round(ms / 10)
    seconds, cs = divmod(centiseconds, 100)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:d}:{minute:02d}:{second:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("{", "").replace("}", "").replace("\n", r"\N")


def _fairy_tale_burned_caption(item: dict[str, object], *, language: str, subtitle_mode: str | None = None) -> str:
    if item.get("kind") in {"intro", "outro"}:
        if language == "en" and subtitle_mode == "en_only":
            return str(item.get("subtitle_en") or item.get("subtitle_text") or "").strip()
        return str(item.get("subtitle_zh") or item.get("subtitle_en") or item.get("subtitle_text") or "").strip()
    if language == "en" and subtitle_mode == "en_only":
        english = str(item.get("subtitle_en") or "").strip()
        if not english:
            raise ValueError(f"segment {item.get('segment_id') or '未知'} 缺少纯英文烧录字幕文本")
        return english
    if language == "en":
        english = str(item.get("subtitle_en") or "").strip()
        chinese = str(item.get("subtitle_zh") or "").strip()
        if not english or not chinese:
            raise ValueError(f"segment {item.get('segment_id') or '未知'} 缺少英文双语烧录字幕文本")
        return f"{english}\n{chinese}"
    if language == "zh":
        return validate_chinese_track(
            str(item.get("subtitle_text") or ""),
            field_name=f"segment {item.get('segment_id') or '未知'} 中文烧录字幕文本",
        )
    raise ValueError(f"不支持的字幕交付语言: {language}")


def build_fairy_tale_burned_subtitle_ass(
    timeline: list[dict[str, object]], *, language: str, subtitle_mode: str | None = None
) -> str:
    """Build the delivery-specific subtitle track used to burn fairy-tale MP4s."""
    if language not in {"en", "zh"}:
        raise ValueError(f"不支持的字幕交付语言: {language}")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {SEGMENT_ENCODING["width"]}
PlayResY: {SEGMENT_ENCODING["height"]}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: {_FAIRY_TALE_SUBTITLE_STYLE_NAME},{_FAIRY_TALE_SUBTITLE_FONT},{_FAIRY_TALE_SUBTITLE_FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H66000000,-1,0,0,0,100,100,0,0,1,{_FAIRY_TALE_SUBTITLE_OUTLINE},{_FAIRY_TALE_SUBTITLE_SHADOW},2,72,72,{_FAIRY_TALE_SUBTITLE_MARGIN_V},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    for item in timeline:
        caption = _fairy_tale_burned_caption(item, language=language, subtitle_mode=subtitle_mode)
        if not caption:
            continue
        events.append(
            "Dialogue: 0,"
            f"{_ass_time(int(item['start_ms']))},{_ass_time(int(item['end_ms']))},"
            f"{_FAIRY_TALE_SUBTITLE_STYLE_NAME},,0,0,0,,{_ass_escape(caption)}"
        )
    return header + "\n".join(events) + "\n"


def _fairy_tale_subtitle_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FAIRY_TALE_SUBTITLE_FONT_PATHS:
        try:
            return ImageFont.truetype(candidate, _FAIRY_TALE_SUBTITLE_FONT_SIZE)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_fairy_tale_subtitle(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont
) -> list[str]:
    source_lines = [line.strip() for line in text.splitlines() if line.strip()]
    lines: list[str] = []
    for source_line in source_lines or [text.strip()]:
        tokens = source_line.split() if " " in source_line else list(source_line)
        if not tokens:
            continue
        current = tokens[0]
        for token in tokens[1:]:
            separator = " " if " " in source_line else ""
            candidate = f"{current}{separator}{token}"
            width = draw.textbbox((0, 0), candidate, font=font, stroke_width=_FAIRY_TALE_SUBTITLE_OUTLINE)[2]
            if width <= _FAIRY_TALE_SUBTITLE_MAX_WIDTH:
                current = candidate
            else:
                lines.append(current)
                current = token
        lines.append(current)
    if len(lines) <= 2:
        return lines
    return [lines[0], f"{lines[1].rstrip()}…"]


def render_fairy_tale_subtitle_layer(caption: str) -> bytes:
    canvas = Image.new(
        "RGBA",
        (int(SEGMENT_ENCODING["width"]), int(SEGMENT_ENCODING["height"])),
        (0, 0, 0, 0),
    )
    draw = ImageDraw.Draw(canvas)
    font = _fairy_tale_subtitle_font()
    lines = _wrap_fairy_tale_subtitle(draw, caption, font)
    metrics = [draw.textbbox((0, 0), line, font=font, stroke_width=_FAIRY_TALE_SUBTITLE_OUTLINE) for line in lines]
    total_height = sum(bbox[3] - bbox[1] for bbox in metrics) + _FAIRY_TALE_SUBTITLE_LINE_GAP * max(0, len(lines) - 1)
    y = int(SEGMENT_ENCODING["height"]) - _FAIRY_TALE_SUBTITLE_MARGIN_V - total_height
    for line, bbox in zip(lines, metrics, strict=True):
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        x = (int(SEGMENT_ENCODING["width"]) - width) // 2
        draw.text((x + 1, y + _FAIRY_TALE_SUBTITLE_SHADOW), line, font=font, fill=(0, 0, 0, 215))
        draw.text(
            (x, y),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=_FAIRY_TALE_SUBTITLE_OUTLINE,
            stroke_fill=(0, 0, 0, 255),
        )
        y += height + _FAIRY_TALE_SUBTITLE_LINE_GAP
    output = BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()


def write_fairy_tale_subtitle_layers(
    project_id: str,
    *,
    output_relative_dir: str,
    timeline: list[dict[str, object]],
    language: str,
    subtitle_mode: str | None = None,
) -> list[dict[str, object]]:
    layers: list[dict[str, object]] = []
    prefix = output_relative_dir.strip("/")
    for index, item in enumerate(timeline, start=1):
        caption = _fairy_tale_burned_caption(item, language=language, subtitle_mode=subtitle_mode)
        if not caption:
            continue
        stored = write_project_file(
            project_id,
            f"{prefix}/subtitles/layers/cue_{index:03d}.png" if prefix else f"subtitles/layers/cue_{index:03d}.png",
            render_fairy_tale_subtitle_layer(caption),
        )
        layers.append(
            {
                "path": str(stored.path),
                "start_ms": int(item["start_ms"]),
                "end_ms": int(item["end_ms"]),
            }
        )
    return layers


def burn_fairy_tale_subtitles(
    source_path: Path,
    subtitle_layers: list[dict[str, object]],
    output_path: Path,
    *,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> Path:
    if not source_path.is_file():
        raise PicturebookVideoError("烧录字幕缺少最终视频")
    if not subtitle_layers:
        raise PicturebookVideoError("烧录字幕缺少有效字幕层")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-y", "-i", str(source_path.resolve())]
    filter_parts = ["[0:v]setpts=PTS-STARTPTS[base]"]
    previous = "base"
    for index, layer in enumerate(subtitle_layers, start=1):
        layer_path = Path(str(layer["path"]))
        if not layer_path.is_file():
            raise PicturebookVideoError("烧录字幕缺少透明字幕层")
        duration = max(0.01, (int(layer["end_ms"]) - int(layer["start_ms"])) / 1000)
        start = int(layer["start_ms"]) / 1000
        command.extend(
            [
                "-loop",
                "1",
                "-framerate",
                str(SEGMENT_ENCODING["fps"]),
                "-t",
                f"{duration:.3f}",
                "-i",
                str(layer_path.resolve()),
            ]
        )
        layer_name = f"caption{index}"
        output_name = f"overlay{index}"
        filter_parts.append(f"[{index}:v]format=rgba,setpts=PTS-STARTPTS+{start:.3f}/TB[{layer_name}]")
        filter_parts.append(f"[{previous}][{layer_name}]overlay=0:0:eof_action=pass:format=auto[{output_name}]")
        previous = output_name
    command.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            f"[{previous}]",
            "-map",
            "0:a?",
            "-c:v",
            str(SEGMENT_ENCODING["video_codec"]),
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-c:a",
            "copy",
            "-pix_fmt",
            str(SEGMENT_ENCODING["pixel_format"]),
            "-movflags",
            "+faststart",
            str(output_path.resolve()),
        ]
    )
    (ffmpeg_runner or _run_ffmpeg)(command)
    if not output_path.exists() or output_path.stat().st_size <= 0:
        raise PicturebookVideoError("烧录字幕后的最终视频输出为空")
    return output_path


def merge_persisted_fairy_tale_timeline(
    current_timeline: list[dict[str, object]],
    persisted_timeline: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Merge presentation data without allowing stale files to replace assets."""
    persisted_by_segment_id = {
        str(item.get("segment_id")): item
        for item in persisted_timeline
        if isinstance(item, dict) and str(item.get("segment_id") or "").strip()
    }
    asset_link_fields = (
        "comic_page_id",
        "page_id",
        "panel_id",
        "image_asset_id",
        "image_path",
        "audio_asset_id",
        "audio_path",
    )
    merged: list[dict[str, object]] = []
    for item in current_timeline:
        persisted = persisted_by_segment_id.get(str(item["segment_id"]), {})
        combined = {**item, **persisted}
        for field in asset_link_fields:
            if field in item:
                combined[field] = item[field]
        merged.append(combined)
    return merged


def build_fairy_tale_subtitle_timeline_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
    config_snapshot: ProductionConfigSnapshot | dict,
    output_relative_dir: str,
    idempotency_key: str,
) -> dict[str, object]:
    variant = _require_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    snapshot = _coerce_variant_snapshot(variant.language, config_snapshot)
    episode_no, adaptation_id, visual_version_id, timeline = _variant_timeline(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
        episode_id=episode_id,
        require_image_assets=False,
    )
    intro_language = str((variant.asset_reuse_policy_json or {}).get("intro_language") or variant.language)
    intro = latest_channel_intro_package(session, project_id=project_id, episode_id=episode_id, language=intro_language)
    outro_language = str((variant.asset_reuse_policy_json or {}).get("outro_language") or intro_language)
    outro = latest_channel_outro_package(session, project_id=project_id, episode_id=episode_id, language=outro_language)
    if intro is not None:
        timeline = prefix_timeline_with_channel_intro(timeline, intro)
    if outro is not None:
        timeline = append_channel_outro(timeline, outro)
    prefix = output_relative_dir.strip("/")
    subtitle = write_project_text(
        project_id,
        f"{prefix}/subtitles/subtitles.srt" if prefix else "subtitles/subtitles.srt",
        _build_variant_srt(timeline, language=variant.language, subtitle_mode=snapshot.subtitle.mode),
    )
    timeline_file = write_project_text(
        project_id,
        f"{prefix}/video/timeline.json" if prefix else "video/timeline.json",
        json.dumps(timeline, ensure_ascii=False, indent=2),
    )
    subtitle_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.SUBTITLE,
        path=str(subtitle.path),
        mime_type="text/plain",
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            episode_id=episode_id,
            delivery_variant_id=delivery_variant_id,
            language=variant.language,
            output_relative_dir=prefix,
            idempotency_key=idempotency_key,
            subtitle_mode="bilingual" if variant.language == "en" else "zh_only",
            intro_duration_ms=intro.duration_ms if intro is not None else 0,
            intro_asset_id=intro.asset_id if intro is not None else "",
            outro_duration_ms=outro.duration_ms if outro is not None else 0,
            outro_asset_id=outro.asset_id if outro is not None else "",
        ),
    )
    timeline_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type="timeline",
        path=str(timeline_file.path),
        mime_type="application/json",
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            episode_id=episode_id,
            delivery_variant_id=delivery_variant_id,
            language=variant.language,
            output_relative_dir=prefix,
            idempotency_key=idempotency_key,
        ),
    )
    report = record_fairy_tale_production_node_report(
        session,
        delivery_variant_id=delivery_variant_id,
        episode_no=episode_no,
        node_type="subtitle_timeline",
        artifact_ids=[subtitle_asset.asset_id, timeline_asset.asset_id],
        reused_asset_ids=[],
        output_paths={"subtitle": str(subtitle.path), "timeline": str(timeline_file.path)},
    )
    return {
        "status": report["status"],
        "artifact_ids": [subtitle_asset.asset_id, timeline_asset.asset_id],
        "reused_asset_ids": [],
        "output_paths": {"subtitle": str(subtitle.path), "timeline": str(timeline_file.path)},
        "report": report,
    }


_SRT_RANGE = re.compile(
    r"(?P<sh>\d{2}):(?P<sm>\d{2}):(?P<ss>\d{2}),(?P<sms>\d{3})\s+-->\s+"
    r"(?P<eh>\d{2}):(?P<em>\d{2}):(?P<es>\d{2}),(?P<ems>\d{3})"
)


def _packaging_source_paths(variant: PicturebookDeliveryVariant, episode_no: int) -> tuple[Path, Path, int]:
    policy = dict(variant.asset_reuse_policy_json or {})
    media = dict(policy.get("body_media") or {}).get(str(episode_no)) or {}
    video, subtitle = Path(str(media.get("video") or "")), Path(str(media.get("subtitle") or ""))
    if not policy.get("packaging_only") or not video.is_file() or not subtitle.is_file():
        raise PicturebookVideoError("包装制作缺少已验证的正文 MP4 或 SRT")
    try:
        source_intro_duration_ms = max(0, int(media.get("source_intro_duration_ms") or 0))
    except (TypeError, ValueError):
        source_intro_duration_ms = 0
    return video, subtitle, source_intro_duration_ms


def _format_srt_ms(value: int) -> str:
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def _shift_srt(source: str, offset_ms: int) -> str:
    def replace(match: re.Match[str]) -> str:
        groups = match.groupdict()
        start = ((int(groups["sh"]) * 60 + int(groups["sm"])) * 60 + int(groups["ss"])) * 1000 + int(groups["sms"])
        end = ((int(groups["eh"]) * 60 + int(groups["em"])) * 60 + int(groups["es"])) * 1000 + int(groups["ems"])
        return f"{_format_srt_ms(start + offset_ms)} --> {_format_srt_ms(end + offset_ms)}"

    return _SRT_RANGE.sub(replace, source).strip()


def _srt_end_ms(source: str) -> int:
    end_ms = 0
    for match in _SRT_RANGE.finditer(source):
        groups = match.groupdict()
        end_ms = max(
            end_ms,
            ((int(groups["eh"]) * 60 + int(groups["em"])) * 60 + int(groups["es"])) * 1000 + int(groups["ems"]),
        )
    return end_ms


def _strip_srt_prefix(source: str, prefix_ms: int) -> str:
    """Remove a previously packaged intro from a reusable source subtitle."""
    if prefix_ms <= 0:
        return source.strip()
    blocks: list[str] = []
    for block in re.split(r"\n\s*\n", source.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        match = _SRT_RANGE.search(lines[1])
        if match is None:
            continue
        groups = match.groupdict()
        start = ((int(groups["sh"]) * 60 + int(groups["sm"])) * 60 + int(groups["ss"])) * 1000 + int(groups["sms"])
        end = ((int(groups["eh"]) * 60 + int(groups["em"])) * 60 + int(groups["es"])) * 1000 + int(groups["ems"])
        if end <= prefix_ms:
            continue
        start = max(0, start - prefix_ms)
        end -= prefix_ms
        timing = f"{_format_srt_ms(start)} --> {_format_srt_ms(end)}"
        blocks.append("\n".join([str(len(blocks) + 1), timing, *lines[2:]]))
    return "\n\n".join(blocks)


def _english_only_srt(source: str) -> str:
    blocks: list[str] = []
    for block in re.split(r"\n\s*\n", source.strip()):
        lines = block.splitlines()
        text_lines = [
            line for line in lines[2:] if line.strip() and not any("\u4e00" <= char <= "\u9fff" for char in line)
        ]
        if len(lines) >= 3 and text_lines:
            blocks.append("\n".join([*lines[:2], *text_lines]))
    return "\n\n".join(blocks)


def _renumber_srt(source: str) -> str:
    blocks: list[str] = []
    for block in re.split(r"\n\s*\n", source.strip()):
        lines = block.splitlines()
        if len(lines) >= 3:
            blocks.append("\n".join([str(len(blocks) + 1), *lines[1:]]))
    return "\n\n".join(blocks)


def write_fairy_tale_srt_subtitle_layers(
    project_id: str,
    *,
    output_relative_dir: str,
    srt_text: str,
) -> list[dict[str, object]]:
    """Render exact delivery SRT cues into the standard transparent subtitle layers."""
    layers: list[dict[str, object]] = []
    prefix = output_relative_dir.strip("/")
    for block in re.split(r"\n\s*\n", srt_text.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        match = _SRT_RANGE.search(lines[1])
        if match is None:
            continue
        groups = match.groupdict()
        start_ms = ((int(groups["sh"]) * 60 + int(groups["sm"])) * 60 + int(groups["ss"])) * 1000 + int(groups["sms"])
        end_ms = ((int(groups["eh"]) * 60 + int(groups["em"])) * 60 + int(groups["es"])) * 1000 + int(groups["ems"])
        caption = "\n".join(line.strip() for line in lines[2:] if line.strip())
        if not caption or end_ms <= start_ms:
            continue
        stored = write_project_file(
            project_id,
            f"{prefix}/subtitles/layers/cue_{len(layers) + 1:03d}.png",
            render_fairy_tale_subtitle_layer(caption),
        )
        layers.append({"path": str(stored.path), "start_ms": start_ms, "end_ms": end_ms})
    return layers


def build_fairy_tale_packaging_subtitle_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
    output_relative_dir: str,
    idempotency_key: str,
) -> dict[str, object]:
    variant = _require_variant(session, project_id=project_id, delivery_variant_id=delivery_variant_id)
    episode = session.scalar(select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == episode_id))
    if episode is None:
        raise PicturebookVideoError("包装字幕缺少分集")
    policy = dict(variant.asset_reuse_policy_json or {})
    intro_language = str(policy.get("intro_language") or variant.language)
    subtitle_mode = str(policy.get("subtitle_mode") or ("bilingual" if variant.language == "en" else "zh_only"))
    intro = latest_channel_intro_package(session, project_id=project_id, episode_id=episode_id, language=intro_language)
    if intro is None:
        raise PicturebookVideoError("包装字幕缺少频道片头音频")
    outro = latest_channel_outro_package(
        session,
        project_id=project_id,
        episode_id=episode_id,
        language=str(policy.get("outro_language") or intro_language),
    )
    _, source_srt, source_intro_duration_ms = _packaging_source_paths(variant, episode.episode_no)
    prefix = output_relative_dir.strip("/")
    intro_caption = (
        intro.subtitle_en
        if intro_language == "en" and subtitle_mode == "en_only"
        else (intro.subtitle_zh or intro.subtitle_en)
    )
    intro_cue = f"1\n00:00:00,000 --> {_format_srt_ms(intro.duration_ms)}\n{intro_caption}\n"
    body_source = _strip_srt_prefix(source_srt.read_text(encoding="utf-8"), source_intro_duration_ms)
    if variant.language == "en" and subtitle_mode == "en_only":
        body_source = _english_only_srt(body_source)
    body = _shift_srt(body_source, intro.duration_ms)
    subtitle_text = _renumber_srt(intro_cue + "\n" + body)
    if outro is not None:
        outro_start = _srt_end_ms(body)
        outro_caption = (
            outro.subtitle_en
            if intro_language == "en" and subtitle_mode == "en_only"
            else (outro.subtitle_zh or outro.subtitle_en)
        )
        subtitle_text += f"\n\n{len(_SRT_RANGE.findall(subtitle_text)) + 1}\n{_format_srt_ms(outro_start)} --> {_format_srt_ms(outro_start + outro.duration_ms)}\n{outro_caption}\n"
    subtitle = write_project_text(project_id, f"{prefix}/subtitles/subtitles.srt", subtitle_text + "\n")
    timeline = write_project_text(
        project_id,
        f"{prefix}/video/timeline.json",
        json.dumps(
            {
                "packaging_only": True,
                "intro_duration_ms": intro.duration_ms,
                "outro_duration_ms": outro.duration_ms if outro is not None else 0,
                "source_subtitle": str(source_srt),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    subtitle_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.SUBTITLE,
        path=str(subtitle.path),
        mime_type="text/plain",
        metadata={
            "episode_id": episode_id,
            "delivery_variant_id": delivery_variant_id,
            "language": variant.language,
            "intro_duration_ms": intro.duration_ms,
            "source_subtitle": str(source_srt),
            "idempotency_key": idempotency_key,
        },
    )
    timeline_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type="timeline",
        path=str(timeline.path),
        mime_type="application/json",
        metadata={"episode_id": episode_id, "delivery_variant_id": delivery_variant_id, "packaging_only": True},
    )
    report = record_fairy_tale_production_node_report(
        session,
        delivery_variant_id=delivery_variant_id,
        episode_no=episode.episode_no,
        node_type="subtitle_timeline",
        artifact_ids=[subtitle_asset.asset_id, timeline_asset.asset_id],
        reused_asset_ids=[],
        output_paths={"subtitle": str(subtitle.path), "timeline": str(timeline.path)},
    )
    return {
        "status": report["status"],
        "artifact_ids": [subtitle_asset.asset_id, timeline_asset.asset_id],
        "reused_asset_ids": [],
        "output_paths": dict(report["output_paths"]),
        "report": report,
    }


def compose_fairy_tale_video_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
    config_snapshot: ProductionConfigSnapshot | dict,
    output_relative_dir: str,
    idempotency_key: str,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> dict[str, object]:
    variant = _require_variant(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
    )
    snapshot = _coerce_variant_snapshot(variant.language, config_snapshot)
    episode_no, adaptation_id, visual_version_id, timeline = _variant_timeline(
        session,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
        episode_id=episode_id,
        require_image_assets=True,
    )
    prefix = output_relative_dir.strip("/")
    intro_language = str((variant.asset_reuse_policy_json or {}).get("intro_language") or variant.language)
    intro = latest_channel_intro_package(session, project_id=project_id, episode_id=episode_id, language=intro_language)
    outro_language = str((variant.asset_reuse_policy_json or {}).get("outro_language") or intro_language)
    outro = latest_channel_outro_package(session, project_id=project_id, episode_id=episode_id, language=outro_language)
    subtitle_timeline = prefix_timeline_with_channel_intro(timeline, intro) if intro is not None else list(timeline)
    if outro is not None:
        subtitle_timeline = append_channel_outro(subtitle_timeline, outro)
    timeline_path = Path("outputs") / "picturebooks" / project_id / prefix / "video" / "timeline.json"
    if timeline_path.exists():
        persisted_timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
        if not isinstance(persisted_timeline, list):
            raise ValueError("持久化时间轴格式无效")
        timeline = merge_persisted_fairy_tale_timeline(timeline, persisted_timeline)
    if intro is not None:
        # Subtitle generation stores the final timeline with the body already
        # shifted after the intro. Segment rendering must use a zero-based body
        # timeline, then the intro clip is concatenated back afterward.
        timeline = [
            {
                **item,
                "start_ms": max(0, int(item["start_ms"]) - intro.duration_ms),
                "end_ms": max(0, int(item["end_ms"]) - intro.duration_ms),
            }
            for item in timeline
            if item.get("kind") not in {"intro", "outro"}
        ]
    reused_image_asset_ids = sorted({str(item["image_asset_id"]) for item in timeline})
    reused_audio_asset_ids = (
        sorted({str(item["audio_asset_id"]) for item in timeline})
        if (variant.asset_reuse_policy_json or {}).get("recompose_only")
        else []
    )
    reused_asset_ids = sorted({*reused_image_asset_ids, *reused_audio_asset_ids})
    runner = ffmpeg_runner or _run_ffmpeg
    target_width, target_height = SEGMENT_ENCODING["width"], SEGMENT_ENCODING["height"]
    bgm_path: Path | None = None
    if snapshot.bgm.enabled and snapshot.bgm.asset_id:
        bgm_asset = session.execute(
            select(PicturebookAsset).where(
                PicturebookAsset.asset_id == snapshot.bgm.asset_id,
                PicturebookAsset.project_id == project_id,
            )
        ).scalar_one_or_none()
        if bgm_asset is None or not Path(bgm_asset.path).is_file():
            raise ValueError("BGM 资产不存在或不可读取，不能静默忽略音频设置")
        bgm_path = Path(bgm_asset.path)
    audio_mix = {
        "voice_volume": snapshot.voice.volume,
        "bgm_asset_id": snapshot.bgm.asset_id if bgm_path is not None else None,
        "bgm_volume": snapshot.bgm.volume if bgm_path is not None else None,
    }
    timeline = [
        {
            **item,
            "audio_mix": audio_mix,
            "bgm_path": str(bgm_path) if bgm_path is not None else None,
        }
        for item in timeline
    ]
    manifest = build_segment_manifest(timeline)
    segment_records: list[dict[str, object]] = []
    video_prefix = f"{prefix}/video" if prefix else "video"
    subtitle_path = Path("outputs") / "picturebooks" / project_id / prefix / "subtitles" / "subtitles.srt"
    manifest_path = write_project_text(
        project_id,
        f"{video_prefix}/segments/manifest.json",
        json.dumps(segment_records, ensure_ascii=False, indent=2),
    )
    for item in manifest:
        sequence_no = int(item["sequence_no"])
        frame_relative_path = f"{video_prefix}/segments/frames/segment_{sequence_no:03d}.png"
        frame_path = write_project_file(
            project_id,
            frame_relative_path,
            render_segment_frame(
                source_path=str(item["image_path"]),
                width=target_width,
                height=target_height,
                crop_rect=item.get("crop_rect") if isinstance(item.get("crop_rect"), dict) else None,
                landscape_quad=item.get("layout_template") == "landscape_quad_v2",
            ),
        )
        segment_path = (
            Path("outputs") / "picturebooks" / project_id / video_prefix / "segments" / f"segment_{sequence_no:03d}.mp4"
        )
        segment_records.append(
            render_video_segment(
                item,
                frame_path=frame_path.path,
                output_path=segment_path,
                ffmpeg_runner=runner,
            )
        )
        manifest_path = write_project_text(
            project_id,
            f"{video_prefix}/segments/manifest.json",
            json.dumps(segment_records, ensure_ascii=False, indent=2),
        )
    validate_segment_manifest(segment_records)
    video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final.mp4"
    page_turn_summary = compose_page_turn_video(
        segment_records,
        output_path=video_path,
        page_turn=snapshot.page_turn,
        ffmpeg_runner=runner,
    )
    page_turn_manifest = write_project_text(
        project_id,
        f"{video_prefix}/page-turn-manifest.json",
        json.dumps(
            {
                "preset": snapshot.page_turn.preset,
                "direction": snapshot.page_turn.direction,
                "duration_ms": snapshot.page_turn.duration_ms,
                "sound_enabled": snapshot.page_turn.sound_enabled,
                "sound_volume": snapshot.page_turn.sound_volume,
                "transition_scope": "segment",
                "page_count": page_turn_summary.page_count,
                "segment_count": page_turn_summary.segment_count,
                "transition_count": page_turn_summary.transition_count,
                "hard_cut_count": page_turn_summary.hard_cut_count,
                "fallback_reasons": page_turn_summary.fallback_reasons,
                "segments": page_turn_summary.segment_manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    body_video_path = video_path
    if intro is not None:
        intro_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "intro.mp4"
        _render_channel_intro_segment(intro, output_path=intro_path, ffmpeg_runner=runner, music_path=None)
        concat_inputs = [
            {"sequence_no": 1, "video_path": str(intro_path), "encoding_hash": _segment_encoding_hash()},
            {"sequence_no": 2, "video_path": str(body_video_path), "encoding_hash": _segment_encoding_hash()},
        ]
        if outro is not None:
            outro_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "outro.mp4"
            _render_channel_intro_segment(outro, output_path=outro_path, ffmpeg_runner=runner, music_path=None)
            concat_inputs.append(
                {"sequence_no": 3, "video_path": str(outro_path), "encoding_hash": _segment_encoding_hash()}
            )
        video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final-with-intro.mp4"
        concat_video_segments(concat_inputs, output_path=video_path, ffmpeg_runner=runner)
    elif outro is not None:
        outro_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "outro.mp4"
        _render_channel_intro_segment(outro, output_path=outro_path, ffmpeg_runner=runner, music_path=None)
        video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final-with-outro.mp4"
        concat_video_segments(
            [
                {"sequence_no": 1, "video_path": str(body_video_path), "encoding_hash": _segment_encoding_hash()},
                {"sequence_no": 2, "video_path": str(outro_path), "encoding_hash": _segment_encoding_hash()},
            ],
            output_path=video_path,
            ffmpeg_runner=runner,
        )
    plain_video_path = video_path
    subtitle_ass = None
    subtitle_layers: list[dict[str, object]] = []
    if variant.language == "zh":
        subtitle_ass = write_project_text(
            project_id,
            f"{prefix}/subtitles/burned-subtitles.ass" if prefix else "subtitles/burned-subtitles.ass",
            build_fairy_tale_burned_subtitle_ass(
                subtitle_timeline, language=variant.language, subtitle_mode=snapshot.subtitle.mode
            ),
        )
        subtitle_layers = write_fairy_tale_subtitle_layers(
            project_id,
            output_relative_dir=prefix,
            timeline=subtitle_timeline,
            language=variant.language,
            subtitle_mode=snapshot.subtitle.mode,
        )
        burned_video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final-burned.mp4"
        video_path = burn_fairy_tale_subtitles(
            video_path,
            subtitle_layers,
            burned_video_path,
            ffmpeg_runner=runner,
        )
    total_duration_ms = (
        sum(int(item["duration_ms"]) for item in timeline)
        + (intro.duration_ms if intro is not None else 0)
        + (outro.duration_ms if outro is not None else 0)
    )
    asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.VIDEO,
        path=str(video_path),
        mime_type="video/mp4",
        provider="ffmpeg",
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            episode_id=episode_id,
            delivery_variant_id=delivery_variant_id,
            language=variant.language,
            idempotency_key=idempotency_key,
            output_relative_dir=prefix,
            renderer=SEGMENT_RENDERER_VERSION,
            resolution={"width": target_width, "height": target_height},
            shared_image_asset_ids=reused_image_asset_ids,
            reused_audio_asset_ids=reused_audio_asset_ids,
            segment_manifest=str(manifest_path.path),
            segment_count=len(segment_records),
            encoding=dict(SEGMENT_ENCODING),
            encoding_hash=_segment_encoding_hash(),
            duration_ms=total_duration_ms,
            intro_duration_ms=intro.duration_ms if intro is not None else 0,
            intro_asset_id=intro.asset_id if intro is not None else "",
            outro_duration_ms=outro.duration_ms if outro is not None else 0,
            outro_asset_id=outro.asset_id if outro is not None else "",
            body_video_path=str(body_video_path),
            subtitle_path=str(subtitle_path),
            plain_video_path=str(plain_video_path),
            captioned_video_path=str(video_path) if variant.language == "zh" else "",
            burned_subtitle_path=str(subtitle_ass.path) if subtitle_ass is not None else "",
            subtitle_burn=(
                {
                    "font": _FAIRY_TALE_SUBTITLE_FONT,
                    "font_size": _FAIRY_TALE_SUBTITLE_FONT_SIZE,
                    "outline": _FAIRY_TALE_SUBTITLE_OUTLINE,
                    "shadow": _FAIRY_TALE_SUBTITLE_SHADOW,
                    "margin_v": _FAIRY_TALE_SUBTITLE_MARGIN_V,
                    "layer_count": len(subtitle_layers),
                }
                if variant.language == "zh"
                else {}
            ),
            page_turn={
                "preset": snapshot.page_turn.preset,
                "direction": snapshot.page_turn.direction,
                "duration_ms": snapshot.page_turn.duration_ms,
                "sound_enabled": snapshot.page_turn.sound_enabled,
                "sound_volume": snapshot.page_turn.sound_volume,
                "transition_scope": "segment",
                "page_count": page_turn_summary.page_count,
                "segment_count": page_turn_summary.segment_count,
                "transition_count": page_turn_summary.transition_count,
                "hard_cut_count": page_turn_summary.hard_cut_count,
                "fallback_reasons": page_turn_summary.fallback_reasons,
                "manifest_path": str(page_turn_manifest.path),
            },
        ),
    )
    report = record_fairy_tale_production_node_report(
        session,
        delivery_variant_id=delivery_variant_id,
        episode_no=episode_no,
        node_type="video_compose",
        artifact_ids=[asset.asset_id],
        reused_asset_ids=reused_asset_ids,
        output_paths={
            "video": str(video_path),
            "plain_video": str(plain_video_path),
            "subtitle": str(subtitle_path),
            **({"captioned_video": str(video_path)} if variant.language == "zh" else {}),
            "segment_manifest": str(manifest_path.path),
            "page_turn_manifest": str(page_turn_manifest.path),
        },
        errors=[],
    )
    return {
        "status": report["status"],
        "artifact_ids": [asset.asset_id],
        "reused_asset_ids": reused_asset_ids,
        "output_paths": {
            "video": str(video_path),
            "plain_video": str(plain_video_path),
            "subtitle": str(subtitle_path),
            **({"captioned_video": str(video_path)} if variant.language == "zh" else {}),
            "segment_manifest": str(manifest_path.path),
            "page_turn_manifest": str(page_turn_manifest.path),
        },
        "report": report,
    }


def compose_fairy_tale_packaging_video_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    episode_id: str,
    output_relative_dir: str,
    idempotency_key: str,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> dict[str, object]:
    variant = _require_variant(session, project_id=project_id, delivery_variant_id=delivery_variant_id)
    episode = session.scalar(select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == episode_id))
    if episode is None:
        raise PicturebookVideoError("包装合成缺少分集")
    source_video, _, _ = _packaging_source_paths(variant, episode.episode_no)
    policy = dict(variant.asset_reuse_policy_json or {})
    intro_language = str(policy.get("intro_language") or variant.language)
    intro = latest_channel_intro_package(session, project_id=project_id, episode_id=episode_id, language=intro_language)
    if intro is None:
        raise PicturebookVideoError("包装合成缺少频道片头")
    outro = latest_channel_outro_package(
        session,
        project_id=project_id,
        episode_id=episode_id,
        language=str(policy.get("outro_language") or intro_language),
    )
    prefix = output_relative_dir.strip("/")
    video_prefix = f"{prefix}/video"
    runner = ffmpeg_runner or _run_ffmpeg
    intro_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "intro.mp4"
    _render_channel_intro_segment(intro, output_path=intro_path, ffmpeg_runner=runner, music_path=None)
    video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final-with-intro.mp4"
    concat_inputs = [
        {"sequence_no": 1, "video_path": str(intro_path), "encoding_hash": _segment_encoding_hash()},
        {"sequence_no": 2, "video_path": str(source_video), "encoding_hash": _segment_encoding_hash()},
    ]
    if outro is not None:
        outro_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "outro.mp4"
        _render_channel_intro_segment(outro, output_path=outro_path, ffmpeg_runner=runner, music_path=None)
        concat_inputs.append(
            {"sequence_no": 3, "video_path": str(outro_path), "encoding_hash": _segment_encoding_hash()}
        )
    concat_video_segments(concat_inputs, output_path=video_path, ffmpeg_runner=runner)
    subtitle_path = Path("outputs") / "picturebooks" / project_id / prefix / "subtitles" / "subtitles.srt"
    subtitle_mode = str(policy.get("subtitle_mode") or ("bilingual" if variant.language == "en" else "zh_only"))
    captioned_video_path: Path | None = None
    if variant.language == "zh" or subtitle_mode == "bilingual":
        subtitle_layers = write_fairy_tale_srt_subtitle_layers(
            project_id,
            output_relative_dir=prefix,
            srt_text=subtitle_path.read_text(encoding="utf-8"),
        )
        captioned_video_path = Path("outputs") / "picturebooks" / project_id / video_prefix / "final-burned.mp4"
        burn_fairy_tale_subtitles(video_path, subtitle_layers, captioned_video_path, ffmpeg_runner=runner)
    manifest = write_project_text(
        project_id,
        f"{video_prefix}/packaging-manifest.json",
        json.dumps(
            {"packaging_only": True, "intro": str(intro_path), "source_video": str(source_video)},
            ensure_ascii=False,
            indent=2,
        ),
    )
    asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.VIDEO,
        path=str(video_path),
        mime_type="video/mp4",
        provider="ffmpeg",
        metadata={
            "episode_id": episode_id,
            "delivery_variant_id": delivery_variant_id,
            "language": variant.language,
            "packaging_only": True,
            "intro_duration_ms": intro.duration_ms,
            "intro_asset_id": intro.asset_id,
            "outro_duration_ms": outro.duration_ms if outro is not None else 0,
            "outro_asset_id": outro.asset_id if outro is not None else "",
            "source_video": str(source_video),
            "resolution": {"width": 1920, "height": 1080},
            "idempotency_key": idempotency_key,
        },
    )
    reused_assets = [intro.asset_id] + ([outro.asset_id] if outro is not None else [])
    output_paths = {
        "video": str(video_path),
        "plain_video": str(video_path),
        "subtitle": str(subtitle_path),
        "segment_manifest": str(manifest.path),
        **({"captioned_video": str(captioned_video_path)} if captioned_video_path is not None else {}),
    }
    report = record_fairy_tale_production_node_report(
        session,
        delivery_variant_id=delivery_variant_id,
        episode_no=episode.episode_no,
        node_type="video_compose",
        artifact_ids=[asset.asset_id],
        reused_asset_ids=reused_assets,
        output_paths=output_paths,
    )
    output_paths = dict(report["output_paths"])
    output_paths.setdefault("plain_video", str(video_path))
    if captioned_video_path is not None:
        output_paths.setdefault("captioned_video", str(captioned_video_path))
    output_paths.setdefault("subtitle", str(subtitle_path))
    output_paths.setdefault("segment_manifest", str(manifest.path))
    output_paths.setdefault("video", str(video_path))
    return {
        "status": report["status"],
        "artifact_ids": [asset.asset_id],
        "reused_asset_ids": reused_assets,
        "output_paths": output_paths,
        "report": report,
    }
