"""Character design-sheet generation for confirmed fairy-tale comic projects."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps
from sqlalchemy import select

from taletoon.db.models import FairyTaleCharacterDesignSheet, FairyTaleVisualVersion
from taletoon.image_generation.client import ImageGenerationError
from taletoon.picturebook.character_design_prompts import build_character_design_prompt
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.image_pipeline import ImageProvider, _default_image_provider
from taletoon.picturebook.repositories import create_picturebook_asset, get_picturebook_project
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.storage import write_project_file

DESIGN_RENDERER = "fairy_tale_character_design_v1"
CHARACTER_DESIGN_SHEET_SIZE = (1600, 900)


def _is_content_policy_violation(exc: Exception) -> bool:
    message = str(exc).casefold()
    return "content_policy_violation" in message or "third-party content" in message


def normalize_character_design_sheet(
    image_bytes: bytes,
    target_size: tuple[int, int] = CHARACTER_DESIGN_SHEET_SIZE,
) -> bytes:
    """Place a generated turnaround sheet on a landscape canvas without cropping it."""
    with Image.open(BytesIO(image_bytes)) as image:
        source = ImageOps.exif_transpose(image).convert("RGB")
        source.thumbnail(target_size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", target_size, "white")
        offset = ((target_size[0] - source.width) // 2, (target_size[1] - source.height) // 2)
        canvas.paste(source, offset)
        output = BytesIO()
        canvas.save(output, format="PNG")
    return output.getvalue()


def generate_character_design_sheets(
    session,
    *,
    project_id: str,
    visual_version_id: str,
    character_ids: list[str] | None = None,
    sheet_ids: list[str] | None = None,
    regenerate: bool = False,
    provider: ImageProvider | None = None,
) -> dict:
    """Generate one turnaround sheet asset per selected character/form."""
    if get_picturebook_project(session, project_id) is None:
        raise ValueError("绘本项目不存在")
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.project_id == project_id,
        )
    )
    if visual is None:
        raise ValueError("角色视觉版本不存在")
    if visual.status == "approved":
        raise ValueError("角色视觉版本已确认，不能原地重生设定板")
    wanted = set(character_ids or [])
    wanted_sheets = set(sheet_ids or [])
    provider = provider or _default_image_provider
    sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet)
        .where(FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id)
        .order_by(FairyTaleCharacterDesignSheet.character_id, FairyTaleCharacterDesignSheet.form_key)
    ).all()
    result = {"generated": 0, "skipped": 0, "failed_sheets": [], "failed_sheet_details": [], "asset_ids": []}
    for sheet in sheets:
        if wanted and sheet.character_id not in wanted:
            continue
        if wanted_sheets and sheet.sheet_id not in wanted_sheets:
            continue
        asset_ids = dict(sheet.asset_ids_json or {})
        if asset_ids.get("sheet") and not regenerate:
            result["skipped"] += 1
            continue
        prompt = build_character_design_prompt(
            style_preset=visual.style_preset,
            character_id=sheet.character_id,
            form_key=sheet.form_key,
            design_spec=sheet.design_spec_json or {},
        )
        try:
            try:
                image = normalize_character_design_sheet(provider(prompt))
            except ImageGenerationError as exc:
                if not _is_content_policy_violation(exc):
                    raise
                # Some gateways reject public-domain names as too similar to
                # a known character. Retry once with an original generic
                # description; successful sheets remain untouched.
                prompt = build_character_design_prompt(
                    style_preset=visual.style_preset,
                    character_id=sheet.character_id,
                    form_key=sheet.form_key,
                    design_spec=sheet.design_spec_json or {},
                    policy_safe=True,
                )
                image = normalize_character_design_sheet(provider(prompt))
            stored = write_project_file(
                project_id,
                f"comic-v{visual.version_no}/characters/{sheet.character_id}-{sheet.form_key}-turnaround.png",
                image,
            )
            asset = create_picturebook_asset(
                session,
                project_id=project_id,
                asset_type=AssetType.IMAGE,
                path=str(stored.path),
                mime_type="image/png",
                provider="image_provider",
                prompt=prompt,
                metadata={
                    **comic_asset_metadata(
                        adaptation_id=visual.adaptation_id,
                        visual_version_id=visual_version_id,
                        quality_status="pending",
                    ),
                    "renderer": DESIGN_RENDERER,
                    "character_id": sheet.character_id,
                    "form_key": sheet.form_key,
                    "view_layout": "front_side_back_turnaround_sheet",
                    "aspect_ratio": "16:9",
                    "canvas_size": {"width": CHARACTER_DESIGN_SHEET_SIZE[0], "height": CHARACTER_DESIGN_SHEET_SIZE[1]},
                },
            )
            asset_ids["sheet"] = asset.asset_id
            result["generated"] += 1
            result["asset_ids"].append(asset.asset_id)
            sheet.asset_ids_json = asset_ids
            sheet.status = "ready_for_review"
        except Exception as exc:
            result["failed_sheets"].append(sheet.sheet_id)
            result["failed_sheet_details"].append(
                {
                    "sheet_id": sheet.sheet_id,
                    "character_id": sheet.character_id,
                    "form_key": sheet.form_key,
                    "error_type": type(exc).__name__,
                    "error_detail": str(exc),
                }
            )
    session.flush()
    return result
