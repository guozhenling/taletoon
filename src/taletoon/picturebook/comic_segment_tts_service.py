"""Segment-level English narration for the panel-based comic renderer."""

from __future__ import annotations

from sqlalchemy import select

from taletoon.db.models import FairyTaleComicPage, FairyTaleComicPanel, FairyTaleNarrativeSegment
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata, latest_comic_asset
from taletoon.picturebook.comic_panel_service import list_canonical_comic_pages
from taletoon.picturebook.comic_subtitle_service import split_narrative_segment
from taletoon.picturebook.comic_text_quality import validate_english_track
from taletoon.picturebook.repositories import create_picturebook_asset, get_picturebook_project
from taletoon.picturebook.schemas import AssetType, AudioBytesResult
from taletoon.picturebook.storage import write_project_file
from taletoon.picturebook.tts_client import _default_tts_provider, _invoke_tts_provider, _resolve_tts_context


def generate_comic_segment_tts(
    session,
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    voice: str = "alloy",
    speed: float = 1.08,
    regenerate: bool = False,
    provider=None,
    subtitle_config: dict | None = None,
) -> dict:
    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    provider = provider or _default_tts_provider
    effective_speed, narration_prompt = _resolve_tts_context(project, speed)
    pages = list_canonical_comic_pages(
        session,
        episode_id=episode_id,
        visual_version_id=visual_version_id,
        status="confirmed",
    )
    result = {
        "generated": 0,
        "skipped": 0,
        "provider_calls": 0,
        "deduplicated_segments": 0,
        "failed_segments": [],
        "failed_segment_details": [],
        "asset_ids": [],
    }
    jobs: list[tuple[FairyTaleComicPage, FairyTaleComicPanel, FairyTaleNarrativeSegment, str]] = []
    for page in pages:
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
                try:
                    text = validate_english_track(
                        segment.tts_text_en, field_name=f"片段 {segment.segment_id} 英文配音文本"
                    )
                    validate_english_track(segment.subtitle_en, field_name=f"片段 {segment.segment_id} 英文字幕")
                except Exception as exc:
                    result["failed_segments"].append(segment.segment_id)
                    result["failed_segment_details"].append({"segment_id": segment.segment_id, "error": str(exc)})
                    continue
                jobs.append((page, panel, segment, text))
    if result["failed_segments"]:
        session.flush()
        return result
    audio_cache: dict[tuple[str, str, float, str | None], tuple[AudioBytesResult, str]] = {}
    for page, panel, segment, text in jobs:
        cues = split_narrative_segment(
            {
                "segment_id": segment.segment_id,
                "source_segment_id": segment.source_segment_id,
                "subtitle_en": segment.subtitle_en,
                "subtitle_zh": segment.subtitle_zh,
                "tts_text_en": text,
                "intentional_repeat": segment.intentional_repeat,
            },
            width=1080,
            height=1920,
            config=subtitle_config,
        )
        segment.source_segment_id = segment.source_segment_id or segment.segment_id
        segment.subtitle_layout_json = {"cues": cues}
        total_duration = 0
        for cue in cues:
            existing = latest_comic_asset(
                session,
                project_id=project_id,
                asset_type=AssetType.AUDIO.value,
                adaptation_id=adaptation_id,
                visual_version_id=visual_version_id,
                segment_id=segment.segment_id,
                cue_id=cue["cue_id"],
            )
            if existing and not regenerate:
                total_duration += int((existing.asset_metadata or {}).get("duration_ms") or segment.duration_ms or 0)
                result["skipped"] += 1
                continue
            try:
                cue_text = cue["tts_text_en"]
                cache_key = (cue_text.casefold(), voice, effective_speed, narration_prompt)
                cached = audio_cache.get(cache_key)
                if cached is None:
                    audio = _invoke_tts_provider(provider, cue_text, voice, effective_speed, narration_prompt)
                    stored = write_project_file(
                        project_id,
                        f"comic-v{visual_version_id}/audio/{cue['cue_id']}{audio.extension}",
                        audio.audio_bytes,
                    )
                    audio_cache[cache_key] = (audio, str(stored.path))
                    audio_path = str(stored.path)
                    result["provider_calls"] += 1
                else:
                    audio, audio_path = cached
                    result["deduplicated_segments"] += 1
                asset = create_picturebook_asset(
                    session,
                    project_id=project_id,
                    asset_type=AssetType.AUDIO,
                    path=audio_path,
                    mime_type=audio.mime_type,
                    provider="tts_provider",
                    prompt=cue_text,
                    metadata=comic_asset_metadata(
                        adaptation_id=adaptation_id,
                        visual_version_id=visual_version_id,
                        comic_page_id=page.comic_page_id,
                        panel_id=panel.panel_id,
                        segment_id=segment.segment_id,
                        cue_id=cue["cue_id"],
                        source_segment_id=cue["source_segment_id"],
                        cue_no=cue["cue_no"],
                        episode_id=episode_id,
                        duration_ms=audio.duration_ms,
                        voice=voice,
                        speed=effective_speed,
                    ),
                )
                total_duration += audio.duration_ms
                result["generated"] += 1
                result["asset_ids"].append(asset.asset_id)
            except Exception as exc:
                result["failed_segments"].append(segment.segment_id)
                result["failed_segment_details"].append(
                    {"segment_id": segment.segment_id, "cue_id": cue["cue_id"], "error": str(exc)}
                )
        segment.duration_ms = total_duration
    session.flush()
    return result
