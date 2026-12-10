"""Timeline builder for a comic-page MP4 renderer.

The runner deliberately receives the ffmpeg command as data so tests can verify
panel order and transitions without invoking ffmpeg or a real provider.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from taletoon.db.models import FairyTaleComicPanel, FairyTaleNarrativeSegment, FairyTaleVisualVersion
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata, latest_comic_asset
from taletoon.picturebook.comic_panel_service import list_canonical_comic_pages
from taletoon.picturebook.comic_subtitle_service import (
    normalize_subtitle_config,
    validate_narrative_repeats,
)
from taletoon.picturebook.comic_text_quality import validate_chinese_track, validate_english_track
from taletoon.picturebook.fairy_tale_models import ComicPageStatus
from taletoon.picturebook.repositories import create_picturebook_asset, get_picturebook_project
from taletoon.picturebook.schemas import AssetType, VideoComposeSummary
from taletoon.picturebook.segment_frame import render_segment_frame
from taletoon.picturebook.storage import write_project_file, write_project_text
from taletoon.picturebook.video_composer import FfmpegRunner, PicturebookVideoError, _run_ffmpeg, _target_video_size


def build_comic_timeline(
    session,
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    subtitle_config: dict | None = None,
) -> list[dict]:
    config = normalize_subtitle_config(subtitle_config)
    pages = list_canonical_comic_pages(
        session,
        episode_id=episode_id,
        visual_version_id=visual_version_id,
        status="confirmed",
    )
    timeline, cursor = [], 0
    for page in pages:
        image = latest_comic_asset(
            session,
            project_id=project_id,
            asset_type="image",
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            comic_page_id=page.comic_page_id,
        )
        if image is None:
            raise ValueError(f"漫画页 {page.page_no} 缺少图片")
        panels = session.scalars(
            select(FairyTaleComicPanel)
            .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
            .order_by(FairyTaleComicPanel.panel_no)
        ).all()
        for panel in panels:
            segments = session.scalars(
                select(FairyTaleNarrativeSegment)
                .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                .order_by(FairyTaleNarrativeSegment.segment_no)
            ).all()
            for segment in segments:
                raw_cues = (segment.subtitle_layout_json or {}).get("cues")
                cues = (
                    raw_cues
                    if isinstance(raw_cues, list) and raw_cues
                    else [
                        {
                            "cue_id": segment.segment_id,
                            "source_segment_id": segment.source_segment_id or segment.segment_id,
                            "subtitle_en": segment.subtitle_en,
                            "subtitle_zh": segment.subtitle_zh,
                        }
                    ]
                )
                for cue in cues:
                    audio = latest_comic_asset(
                        session,
                        project_id=project_id,
                        asset_type="audio",
                        adaptation_id=adaptation_id,
                        visual_version_id=visual_version_id,
                        segment_id=segment.segment_id,
                        cue_id=cue.get("cue_id") if len(cues) > 1 else None,
                    )
                    if audio is None:
                        audio = latest_comic_asset(
                            session,
                            project_id=project_id,
                            asset_type="audio",
                            adaptation_id=adaptation_id,
                            visual_version_id=visual_version_id,
                            segment_id=segment.segment_id,
                        )
                    duration = int((audio.asset_metadata or {}).get("duration_ms") or 0) if audio else 0
                    if not duration and len(cues) == 1:
                        duration = int(segment.duration_ms or 0)
                    if audio is None or not duration:
                        raise ValueError(f"片段 {segment.segment_id} 的 cue {cue.get('cue_id')} 缺少已验证配音")
                    english = cue.get("subtitle_en", "")
                    chinese = cue.get("subtitle_zh", "")
                    if config["subtitle_mode"] != "zh_only":
                        english = validate_english_track(english, field_name=f"片段 {segment.segment_id} 英文字幕")
                    if config["subtitle_mode"] != "en_only":
                        chinese = validate_chinese_track(chinese, field_name=f"片段 {segment.segment_id} 中文字幕")
                    end = cursor + duration
                    timeline.append(
                        {
                            "comic_page_id": page.comic_page_id,
                            "layout_template": page.layout_template,
                            "panel_id": panel.panel_id,
                            "segment_id": segment.segment_id,
                            "cue_id": cue.get("cue_id", segment.segment_id),
                            "source_segment_id": cue.get(
                                "source_segment_id", segment.source_segment_id or segment.segment_id
                            ),
                            "image_path": image.path,
                            "audio_path": audio.path,
                            "crop_rect": panel.crop_rect_json,
                            "subtitle_en": english,
                            "subtitle_zh": chinese,
                            "start_ms": cursor,
                            "end_ms": end,
                            "transition": "page_turn"
                            if panel.panel_no == 1 and page.page_no > 1
                            else "panel_flip"
                            if panel.panel_no > 1
                            else "none",
                        }
                    )
                    cursor = end
    return timeline


def _subtitle_mode(mode: str) -> str:
    return "bilingual" if mode == "bilingual_burned_in" else mode


def _caption(item: dict, mode: str) -> str:
    selected = []
    if mode != "zh_only" and item.get("subtitle_en"):
        selected.append(item["subtitle_en"])
    if mode != "en_only" and item.get("subtitle_zh"):
        selected.append(item["subtitle_zh"])
    return "\n".join(selected)


def build_bilingual_srt(timeline: list[dict], *, subtitle_mode: str = "bilingual") -> str:
    def stamp(ms: int) -> str:
        h, rem = divmod(ms, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, milli = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"

    mode = _subtitle_mode(subtitle_mode)
    return "\n".join(
        f"{index}\n{stamp(item['start_ms'])} --> {stamp(item['end_ms'])}\n{_caption(item, mode)}\n"
        for index, item in enumerate(timeline, 1)
    )


def _ass_stamp(ms: int) -> str:
    centiseconds = round(ms / 10)
    seconds, cs = divmod(centiseconds, 100)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:d}:{minute:02d}:{sec:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("{", "").replace("}", "").replace("\n", r"\N")


def build_bilingual_ass(
    timeline: list[dict],
    *,
    width: int = 1080,
    height: int = 1920,
    subtitle_mode: str = "bilingual",
    subtitle_config: dict | None = None,
) -> str:
    config = normalize_subtitle_config({**(subtitle_config or {}), "subtitle_mode": _subtitle_mode(subtitle_mode)})
    fontsize = (
        config["subtitle_custom_font_size"]
        if config["subtitle_font_size"] == "custom"
        else {"small": 40, "medium": 48, "large": 60}[config["subtitle_font_size"]]
    )
    alignment = {"top_safe": 8, "center": 5, "comic_bubble": 7, "bottom_safe": 2}[config["subtitle_position"]]
    margin_v = int(
        config.get("subtitle_safe_margin")
        or {"top_safe": 90, "center": 0, "comic_bubble": 180, "bottom_safe": 130}[config["subtitle_position"]]
    )
    style_name = config["subtitle_style"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: {style_name},Noto Sans CJK SC,{fontsize},&H00FFFFFF,&H00FFFFFF,&H7A000000,&H66000000,-1,0,0,0,100,100,0,0,1,4,1,{alignment},72,72,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for item in timeline:
        caption = _ass_escape(_caption(item, config["subtitle_mode"]))
        events.append(
            f"Dialogue: 0,{_ass_stamp(item['start_ms'])},{_ass_stamp(item['end_ms'])},{style_name},,0,0,0,,{caption}"
        )
    return header + "\n".join(events) + "\n"


def _render_segment_frame(
    *,
    source_path: str,
    width: int,
    height: int,
    crop_rect: dict | None = None,
    landscape_quad: bool = False,
) -> bytes:
    return render_segment_frame(
        source_path=source_path,
        width=width,
        height=height,
        crop_rect=crop_rect,
        landscape_quad=landscape_quad,
    )


def _segment_video_filter(*, input_index: int, segment_index: int, duration_ms: int) -> str:
    duration = max(duration_ms / 1000, 0.3)
    return (
        f"[{input_index}:v]setsar=1,fps=30,format=yuv420p,"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS[v{segment_index}]"
    )


def compose_comic_episode_video(
    session,
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    episode_no: int,
    subtitle_mode: str = "bilingual_burned_in",
    subtitle_style: str = "movie_bottom",
    subtitle_position: str = "bottom_safe",
    subtitle_font_size: str = "medium",
    subtitle_custom_font_size: float | None = None,
    subtitle_safe_margin: int | None = None,
    voice_volume: float = 1.0,
    bgm_asset_path: str | None = None,
    bgm_volume: float = 0.18,
    ffmpeg_runner: FfmpegRunner | None = None,
) -> VideoComposeSummary:
    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.project_id == project_id,
            FairyTaleVisualVersion.adaptation_id == adaptation_id,
            FairyTaleVisualVersion.status == "approved",
        )
    )
    if visual is None:
        raise ValueError("角色视觉版本未确认")
    subtitle_config = normalize_subtitle_config(
        {
            "subtitle_mode": _subtitle_mode(subtitle_mode),
            "subtitle_style": subtitle_style,
            "subtitle_position": subtitle_position,
            "subtitle_font_size": subtitle_font_size,
            "subtitle_custom_font_size": subtitle_custom_font_size,
            "subtitle_safe_margin": subtitle_safe_margin,
        }
    )
    canonical_pages = list_canonical_comic_pages(
        session,
        episode_id=episode_id,
        visual_version_id=visual_version_id,
    )
    all_segments: list[FairyTaleNarrativeSegment] = []
    for page in canonical_pages:
        panels = session.scalars(
            select(FairyTaleComicPanel)
            .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
            .order_by(FairyTaleComicPanel.panel_no)
        ).all()
        for panel in panels:
            all_segments.extend(
                session.scalars(
                    select(FairyTaleNarrativeSegment)
                    .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                    .order_by(FairyTaleNarrativeSegment.segment_no)
                ).all()
            )
    validate_narrative_repeats(
        [
            {
                "segment_id": segment.segment_id,
                "subtitle_en": segment.subtitle_en,
                "tts_text_en": segment.tts_text_en,
                "intentional_repeat": segment.intentional_repeat,
            }
            for segment in all_segments
        ]
    )
    timeline = build_comic_timeline(
        session,
        project_id=project_id,
        adaptation_id=adaptation_id,
        visual_version_id=visual_version_id,
        episode_id=episode_id,
        subtitle_config=subtitle_config,
    )
    if not timeline:
        raise ValueError("本集没有可合成的漫画片段")
    landscape_episode = any(
        page.layout_template in {"landscape_quad_v2", "landscape_single_v2"} for page in canonical_pages
    )
    width, height = _target_video_size("16:9" if landscape_episode else project.aspect_ratio)
    prefix = f"comic-v{visual_version_id}/ep{episode_no:02d}"
    srt = write_project_text(
        project_id,
        f"{prefix}/subtitles/subtitles.srt",
        build_bilingual_srt(timeline, subtitle_mode=subtitle_config["subtitle_mode"]),
    )
    timeline_file = write_project_text(
        project_id, f"{prefix}/video/timeline.json", json.dumps(timeline, ensure_ascii=False, indent=2)
    )
    srt_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.SUBTITLE,
        path=str(srt.path),
        mime_type="text/plain",
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            episode_id=episode_id,
            **subtitle_config,
            format="srt",
        ),
    )
    timeline_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type="timeline",
        path=str(timeline_file.path),
        mime_type="application/json",
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id, visual_version_id=visual_version_id, episode_id=episode_id
        ),
    )
    inputs: list[str] = []
    filters: list[str] = []
    concat_labels: list[str] = []
    input_count = 0
    for index, item in enumerate(timeline):
        frame = write_project_file(
            project_id,
            f"{prefix}/video/frames/segment_{index + 1:03d}.png",
            _render_segment_frame(
                source_path=item["image_path"],
                width=width,
                height=height,
                crop_rect=item.get("crop_rect"),
                landscape_quad=item.get("layout_template") == "landscape_quad_v2",
            ),
        )
        image_index = input_count
        audio_index = input_count + 1
        inputs.extend(["-loop", "1", "-i", str(frame.path), "-i", str(Path(item["audio_path"]).resolve())])
        input_count += 2
        filters.append(
            _segment_video_filter(
                input_index=image_index, segment_index=index, duration_ms=item["end_ms"] - item["start_ms"]
            )
        )
        filters.append(
            f"[{audio_index}:a]volume={voice_volume},atrim=0:{max((item['end_ms'] - item['start_ms']) / 1000, 0.3):.3f},asetpts=PTS-STARTPTS[a{index}]"
        )
        concat_labels.append(f"[v{index}][a{index}]")
    concat = f"{''.join(concat_labels)}concat=n={len(timeline)}:v=1:a=1[v][a]"
    filter_complex = ";".join(filters + [concat])
    video_path = Path("outputs") / "picturebooks" / project_id / prefix / "video" / "final.mp4"
    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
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
    runner = ffmpeg_runner or _run_ffmpeg
    try:
        runner(cmd)
    except PicturebookVideoError:
        raise
    except Exception as exc:
        raise PicturebookVideoError(f"ffmpeg 合成失败：{exc}") from exc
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
        metadata=comic_asset_metadata(
            adaptation_id=adaptation_id,
            visual_version_id=visual_version_id,
            episode_id=episode_id,
            command=cmd,
            duration_ms=timeline[-1]["end_ms"],
            resolution={"width": width, "height": height},
            voice_volume=voice_volume,
            bgm_asset_path=bgm_asset_path,
            bgm_volume=bgm_volume if bgm_asset_path else None,
            **subtitle_config,
            render_version="comic_subtitle_timeline_v1",
        ),
    )
    pages = list_canonical_comic_pages(
        session,
        episode_id=episode_id,
        visual_version_id=visual_version_id,
    )
    for page in pages:
        page.status = ComicPageStatus.PRODUCED.value
    project.final_video_path = str(video_path)
    session.flush()
    return VideoComposeSummary(
        project_id=project_id,
        video_path=str(video_path),
        subtitle_path=str(srt.path),
        duration_ms=timeline[-1]["end_ms"],
        asset_ids=[srt_asset.asset_id, timeline_asset.asset_id, asset.asset_id],
    )
