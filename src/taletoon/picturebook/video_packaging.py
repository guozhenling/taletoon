"""Production nodes that compose an episode video and its packaged (intro + body) delivery."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from taletoon.db.models import (
    PicturebookAsset,
    StoryEpisodeRecord,
)
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.fairy_tale_intro_package import (
    append_channel_outro,
    latest_channel_intro_package,
    latest_channel_outro_package,
    prefix_timeline_with_channel_intro,
)
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.production_models import (
    ProductionConfigSnapshot,
)
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
)
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.segment_frame import render_segment_frame
from taletoon.picturebook.storage import write_project_file, write_project_text
from taletoon.picturebook.video_render import (
    _FAIRY_TALE_SUBTITLE_FONT,
    _FAIRY_TALE_SUBTITLE_FONT_SIZE,
    _FAIRY_TALE_SUBTITLE_MARGIN_V,
    _FAIRY_TALE_SUBTITLE_OUTLINE,
    _FAIRY_TALE_SUBTITLE_SHADOW,
    SEGMENT_ENCODING,
    SEGMENT_RENDERER_VERSION,
    FfmpegRunner,
    PicturebookVideoError,
    _render_channel_intro_segment,
    _run_ffmpeg,
    _segment_encoding_hash,
    build_segment_manifest,
    compose_page_turn_video,
    concat_video_segments,
    render_video_segment,
    validate_segment_manifest,
)
from taletoon.picturebook.video_timeline import (
    _coerce_variant_snapshot,
    _packaging_source_paths,
    _require_variant,
    _variant_timeline,
    build_fairy_tale_burned_subtitle_ass,
    burn_fairy_tale_subtitles,
    merge_persisted_fairy_tale_timeline,
    write_fairy_tale_srt_subtitle_layers,
    write_fairy_tale_subtitle_layers,
)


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
