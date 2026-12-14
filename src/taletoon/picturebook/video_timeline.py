"""Delivery timelines and subtitles: variant timeline, SRT tracks, burned ASS captions, subtitle nodes."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re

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
    append_channel_outro,
    latest_channel_intro_package,
    latest_channel_outro_package,
    prefix_timeline_with_channel_intro,
)
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.production_models import (
    ProductionConfigSnapshot,
    normalize_delivery_config,
)
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
)
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.storage import write_project_file, write_project_text
from taletoon.picturebook.tts_client import list_fairy_tale_variant_segments
from taletoon.picturebook.video_render import (
    _FAIRY_TALE_SUBTITLE_FONT,
    _FAIRY_TALE_SUBTITLE_FONT_PATHS,
    _FAIRY_TALE_SUBTITLE_FONT_SIZE,
    _FAIRY_TALE_SUBTITLE_LINE_GAP,
    _FAIRY_TALE_SUBTITLE_MARGIN_V,
    _FAIRY_TALE_SUBTITLE_MAX_WIDTH,
    _FAIRY_TALE_SUBTITLE_OUTLINE,
    _FAIRY_TALE_SUBTITLE_SHADOW,
    _FAIRY_TALE_SUBTITLE_STYLE_NAME,
    SEGMENT_ENCODING,
    FfmpegRunner,
    PicturebookVideoError,
    _run_ffmpeg,
    _srt_time,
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
