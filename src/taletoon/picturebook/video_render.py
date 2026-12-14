"""Segment rendering with ffmpeg: encoding contract, segment manifests, concat, page turns, channel intro."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from taletoon.picturebook.fairy_tale_intro_package import (
    ChannelIntroPackage,
)
from taletoon.picturebook.production_models import (
    PageTurnConfig,
)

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
