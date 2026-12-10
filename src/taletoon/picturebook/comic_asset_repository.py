"""Asset access for the panel-based comic renderer.

The legacy page-based helpers intentionally cannot query these assets: mixing
the two renderers is the source of duplicate images and incorrect timelines.
"""

from __future__ import annotations

from typing import Any

from taletoon.db.models import PicturebookAsset
from taletoon.picturebook.schemas import IMAGE_AUDIT_PENDING

RENDERER = "fairy_tale_comic_media_v1"


def comic_asset_metadata(
    *,
    adaptation_id: str,
    visual_version_id: str,
    comic_page_id: str | None = None,
    panel_id: str | None = None,
    segment_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "renderer": RENDERER,
        "adaptation_id": adaptation_id,
        "visual_version_id": visual_version_id,
        "comic_page_id": comic_page_id,
        "panel_id": panel_id,
        "segment_id": segment_id,
        **extra,
    }


def comic_image_audit_metadata(
    *,
    adaptation_id: str,
    visual_version_id: str,
    comic_page_id: str,
    asset_role: str,
    requested_size: str = "",
    actual_size: list[int] | None = None,
    render_size: list[int] | None = None,
    expected_aspect_ratio: str = "",
    fit_strategy: str = "",
    audit_status: str = IMAGE_AUDIT_PENDING,
    audit_code: str = "",
    provider_reference_asset_ids: list[str] | None = None,
    reference_set_hash: str = "",
    prompt_asset_id: str | None = None,
    provider_profile_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build complete, additive audit metadata for a comic image asset."""
    return comic_asset_metadata(
        adaptation_id=adaptation_id,
        visual_version_id=visual_version_id,
        comic_page_id=comic_page_id,
        asset_role=asset_role,
        requested_size=requested_size,
        actual_size=list(actual_size or []),
        render_size=list(render_size or []),
        expected_aspect_ratio=expected_aspect_ratio,
        fit_strategy=fit_strategy,
        audit_status=audit_status,
        audit_code=audit_code,
        provider_reference_asset_ids=list(provider_reference_asset_ids or []),
        reference_set_hash=reference_set_hash,
        prompt_asset_id=prompt_asset_id,
        provider_profile_id=provider_profile_id,
        **extra,
    )


def latest_comic_asset(
    session,
    *,
    project_id: str,
    asset_type: str,
    adaptation_id: str,
    visual_version_id: str,
    comic_page_id: str | None = None,
    panel_id: str | None = None,
    segment_id: str | None = None,
    cue_id: str | None = None,
) -> PicturebookAsset | None:
    """Return only an asset created by the panel renderer with exact identity."""
    rows = (
        session.query(PicturebookAsset)
        .filter_by(project_id=project_id, asset_type=asset_type)
        .order_by(PicturebookAsset.created_at.desc(), PicturebookAsset.id.desc())
        .all()
    )
    for row in rows:
        metadata = row.asset_metadata or {}
        if metadata.get("renderer") != RENDERER:
            continue
        if metadata.get("adaptation_id") != adaptation_id or metadata.get("visual_version_id") != visual_version_id:
            continue
        if comic_page_id is not None and metadata.get("comic_page_id") != comic_page_id:
            continue
        if panel_id is not None and metadata.get("panel_id") != panel_id:
            continue
        if segment_id is not None and metadata.get("segment_id") != segment_id:
            continue
        if cue_id is not None and metadata.get("cue_id") != cue_id:
            continue
        return row
    return None
