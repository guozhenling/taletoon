from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
)
from taletoon.db.row_lock import merge_json
from taletoon.picturebook.production_models import LocalizedSegment, ProductionConfigSnapshot
from taletoon.picturebook.production_repositories import (
    create_delivery_variant as persist_delivery_variant,
)
from taletoon.picturebook.production_repositories import (
    get_delivery_variant,
    upsert_localized_segment,
)


def create_delivery_variant(
    session: Session,
    project_id: str,
    base_variant_id: str | None,
    language: str,
    config: ProductionConfigSnapshot | dict,
) -> PicturebookDeliveryVariant:
    """Create a language variant without copying media files."""
    if language != "zh":
        raise ValueError("localized delivery variants must use language zh")
    if not base_variant_id:
        raise ValueError("a base English variant is required")
    source = get_delivery_variant(session, base_variant_id)
    if source is None or source.project_id != project_id:
        raise ValueError("base variant does not belong to project")
    if source.language != "en":
        raise ValueError("source variant must be English")

    variant = persist_delivery_variant(
        session,
        project_id=project_id,
        base_variant_id=base_variant_id,
        language=language,
        config=config,
    )
    variant.asset_reuse_policy_json = {
        "reuse_visual_assets": True,
        "reuse_bgm_assets": True,
        "regenerate_images": False,
        "image_internal_text_policy": "retain",
    }
    session.flush()
    return variant


def build_localized_segments(
    session: Session,
    variant_id: str,
    source_variant_id: str,
    translate_fn: Callable[[str], str],
) -> list[PicturebookLocalizedSegment]:
    """Build editable localized segment rows from the confirmed English story."""
    target = get_delivery_variant(session, variant_id)
    source = get_delivery_variant(session, source_variant_id)
    if target is None or source is None:
        raise ValueError("delivery variant does not exist")
    if target.language != "zh":
        raise ValueError("target variant must use language zh")
    if source.language != "en":
        raise ValueError("source variant must be English")
    if target.base_variant_id != source_variant_id:
        raise ValueError("target variant is not based on source variant")
    if target.project_id != source.project_id:
        raise ValueError("delivery variants must belong to the same project")

    current_visual = session.execute(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.project_id == source.project_id)
        .where(FairyTaleVisualVersion.status == "approved")
        .order_by(FairyTaleVisualVersion.approved_at.desc(), FairyTaleVisualVersion.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if current_visual is None:
        raise ValueError("project has no approved visual version")
    rows = session.execute(
        select(FairyTaleNarrativeSegment, FairyTaleComicPanel, FairyTaleComicPage)
        .join(FairyTaleComicPanel, FairyTaleComicPanel.panel_id == FairyTaleNarrativeSegment.panel_id)
        .join(FairyTaleComicPage, FairyTaleComicPage.comic_page_id == FairyTaleComicPanel.comic_page_id)
        .where(FairyTaleComicPage.status == "confirmed")
        .where(FairyTaleComicPage.visual_version_id == current_visual.visual_version_id)
        .order_by(
            FairyTaleComicPage.episode_id,
            FairyTaleComicPage.page_no,
            FairyTaleComicPanel.panel_no,
            FairyTaleNarrativeSegment.segment_no,
        )
    ).all()
    localized: list[PicturebookLocalizedSegment] = []
    for sequence_no, (segment, _panel, page) in enumerate(rows, start=1):
        text = translate_fn(str(segment.tts_text_en or segment.subtitle_en or "")).strip()
        subtitle = translate_fn(str(segment.subtitle_en or segment.tts_text_en or "")).strip()
        payload = LocalizedSegment(
            segment_id=f"{variant_id}:{segment.segment_id}",
            delivery_variant_id=variant_id,
            page_id=page.comic_page_id,
            # TTS resolves this value back to FairyTaleNarrativeSegment.segment_id.
            source_segment_id=segment.segment_id,
            language="zh",
            text=text,
            subtitle_text=subtitle,
            sequence_no=sequence_no,
            duration_ms=segment.duration_ms,
            status="draft",
        )
        localized.append(upsert_localized_segment(session, payload))
    session.flush()
    return localized


def update_localized_segment(
    session: Session,
    variant_id: str,
    segment_id: str,
    text: str,
    subtitle_text: str,
) -> object:
    variant = get_delivery_variant(session, variant_id)
    if variant is None or variant.language != "zh":
        raise ValueError("Chinese delivery variant does not exist")
    row = session.execute(
        select(PicturebookLocalizedSegment).where(
            PicturebookLocalizedSegment.delivery_variant_id == variant_id,
            PicturebookLocalizedSegment.segment_id == segment_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValueError("localized segment does not exist")
    row.text = str(text).strip()
    row.subtitle_text = str(subtitle_text).strip()
    row.status = "draft"
    row.audio_asset_id = None
    row.duration_ms = None
    session.flush()
    return row


def build_asset_reuse_manifest(session: Session, source_variant_id: str, target_variant_id: str) -> dict:
    source = get_delivery_variant(session, source_variant_id)
    target = get_delivery_variant(session, target_variant_id)
    if source is None or target is None:
        raise ValueError("delivery variant does not exist")
    if source.language != "en" or target.language != "zh":
        raise ValueError("asset reuse requires English source and Chinese target")
    if target.base_variant_id != source_variant_id or target.project_id != source.project_id:
        raise ValueError("target variant is not based on source variant")

    current_visual = session.execute(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.project_id == source.project_id)
        .where(FairyTaleVisualVersion.status == "approved")
        .order_by(FairyTaleVisualVersion.approved_at.desc(), FairyTaleVisualVersion.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if current_visual is None:
        raise ValueError("project has no approved visual version")
    page_asset_ids = (
        session.execute(
            select(FairyTaleComicPage.image_asset_id)
            .where(FairyTaleComicPage.image_asset_id.is_not(None))
            .where(FairyTaleComicPage.visual_version_id == current_visual.visual_version_id)
            .order_by(FairyTaleComicPage.episode_id, FairyTaleComicPage.page_no)
        )
        .scalars()
        .all()
    )
    image_ids = [str(asset_id) for asset_id in page_asset_ids if asset_id]
    bgm_id = (source.production_config_snapshot_json.get("bgm") or {}).get("asset_id")
    bgm_ids = (
        [str(bgm_id)]
        if bgm_id
        else [
            str(asset.asset_id)
            for asset in session.execute(
                select(PicturebookAsset).where(
                    PicturebookAsset.project_id == source.project_id,
                    PicturebookAsset.asset_type.in_(["bgm", "music"]),
                )
            )
            .scalars()
            .all()
        ]
    )
    manifest = {
        "source_variant_id": source_variant_id,
        "target_variant_id": target_variant_id,
        "image_asset_ids": image_ids,
        "bgm_asset_ids": bgm_ids,
        "image_internal_text_policy": "retain",
        "regenerate_images": False,
    }
    merge_json(
        session,
        PicturebookDeliveryVariant,
        "asset_reuse_policy_json",
        manifest,
        delivery_variant_id=target.delivery_variant_id,
    )
    return manifest
