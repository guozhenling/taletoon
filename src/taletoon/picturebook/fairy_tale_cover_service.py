"""Reference-grounded cover generation for fairy-tale deliveries."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
import json
from typing import Any

from PIL import Image, ImageFilter, ImageOps
from sqlalchemy import select

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
    StoryAdaptationRecord,
    StorySeriesChapterRun,
)
from taletoon.picturebook.comic_page_image_service import (
    _call_provider,
    _character_reference_assets,
    _default_image_provider_with_reference,
)
from taletoon.picturebook.comic_panel_service import normalize_comic_page_character_ids, resolve_page_character_contract
from taletoon.picturebook.repositories import create_picturebook_asset
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.storage import write_project_file
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter

ComicImageProvider = Callable[..., bytes]


class CoverContractError(ValueError):
    pass


@dataclass(frozen=True)
class CoverGenerationResult:
    landscape_asset_id: str
    portrait_asset_id: str
    selected_page_id: str
    reference_asset_ids: list[str]


@dataclass(frozen=True)
class ChapterCoverRequest:
    prompt: str
    negative_prompt: str
    reference_asset_ids: list[str]
    chapter_key: str
    chapter_run_id: str | None
    visual_version_id: str


def select_chapter_story_beat(chapter_key: str, beats: list[Any]) -> dict[str, Any]:
    """Select the first ordered confirmed beat for a chapter, with contract fallback."""
    chapter = get_odyssey_chapter(chapter_key)
    matching = [
        beat
        for beat in beats
        if isinstance(beat, dict) and str(beat.get("chapter_key") or beat.get("source_id") or "") == chapter_key
    ]
    if matching:
        return min(
            matching,
            key=lambda beat: (
                int(beat.get("order") or 0),
                str(beat.get("beat_id") or beat.get("narrative_beat_id") or ""),
            ),
        )
    return {"chapter_key": chapter_key, "summary": chapter.summary, "order": 0}


def validate_chapter_cover_references(
    session,
    *,
    project_id: str,
    visual_version_id: str,
    chapter_key: str,
    reference_asset_ids: list[str],
) -> list[PicturebookAsset]:
    """Validate chapter references against persisted ownership, forms, and metadata."""
    chapter = get_odyssey_chapter(chapter_key)
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.project_id == project_id,
            FairyTaleVisualVersion.status == "approved",
        )
    )
    if visual is None:
        raise CoverContractError("cover_reference_invalid: visual_version")
    chapter_run = session.scalar(
        select(StorySeriesChapterRun).where(
            StorySeriesChapterRun.project_id == project_id,
            StorySeriesChapterRun.chapter_key == chapter_key,
        )
    )
    if chapter_run is not None and chapter_run.visual_version_id and chapter_run.visual_version_id != visual_version_id:
        raise CoverContractError("cover_reference_invalid: chapter_visual_version")
    requested = {str(asset_id) for asset_id in reference_asset_ids if str(asset_id)}
    records: list[PicturebookAsset] = []
    missing_roles: list[str] = []
    for character_id, form_key in chapter.required_forms:
        sheets = session.scalars(
            select(FairyTaleCharacterDesignSheet).where(
                FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id,
                FairyTaleCharacterDesignSheet.character_id == character_id,
                FairyTaleCharacterDesignSheet.form_key == form_key,
                FairyTaleCharacterDesignSheet.status == "approved",
            )
        ).all()
        candidates = [
            str(value)
            for sheet in sheets
            for value in (sheet.asset_ids_json or {}).values()
            if isinstance(value, str) and value in requested
        ]
        if len(candidates) != 1:
            missing_roles.append(f"{character_id}/{form_key}")
            continue
        asset = session.scalar(
            select(PicturebookAsset).where(
                PicturebookAsset.asset_id == candidates[0],
                PicturebookAsset.project_id == project_id,
            )
        )
        metadata = dict(asset.asset_metadata or {}) if asset is not None else {}
        if (
            asset is None
            or metadata.get("asset_role") not in {"character_reference", "character_design_sheet"}
            or metadata.get("character_id") != character_id
            or metadata.get("form_key") != form_key
            or metadata.get("visual_version_id") != visual_version_id
            or (metadata.get("project_id") and metadata.get("project_id") != project_id)
        ):
            missing_roles.append(f"{character_id}/{form_key}")
            continue
        records.append(asset)
    if missing_roles or requested != {asset.asset_id for asset in records}:
        invalid = ", ".join(missing_roles) or "unknown_asset"
        raise CoverContractError(f"cover_reference_invalid: {invalid}")
    return records


def build_chapter_cover_request(
    *,
    chapter_key: str,
    chapter_run_id: str | None = None,
    visual_version_id: str,
    reference_assets: list[Any],
) -> ChapterCoverRequest:
    """Build a cover contract from immutable chapter facts and approved refs."""
    if not reference_assets:
        raise CoverContractError("章节封面缺少已审核角色参考资产")
    chapter = get_odyssey_chapter(chapter_key)
    reference_ids = [
        str(item.get("asset_id") or item.get("id")) if isinstance(item, dict) else str(getattr(item, "asset_id", item))
        for item in reference_assets
    ]
    reference_ids = [item for item in reference_ids if item and item != "None"]
    if not reference_ids:
        raise CoverContractError("章节封面缺少已审核角色参考资产")
    roles = ", ".join(f"{character_id}:{form_key}" for character_id, form_key in chapter.required_forms)
    prompt = (
        f"Odyssey {chapter_key}, chapter {chapter.chapter_no:02d}, {chapter.title_en}. "
        f"Chapter fact: {chapter.summary} "
        f"Depict only the chapter's confirmed roles: {roles}. "
        "Use the approved reference assets for identity and costume continuity. "
        "Show a concrete story event, not a generic fantasy setting."
    )
    negative_prompt = (
        "generic castle, unrelated viewers, unreferenced protagonist, generic fantasy fallback, "
        "characters or props from another chapter, comic panels, collage, split screen, text overlay, "
        "logos, watermark, horror detail, blood, corpse"
    )
    return ChapterCoverRequest(prompt, negative_prompt, reference_ids, chapter_key, chapter_run_id, visual_version_id)


_HOOK_TERMS = (
    "狼",
    "危险",
    "危机",
    "欺骗",
    "追",
    "遇险",
    "救",
    "发现",
    "异常",
    "偷",
    "陷阱",
    "wolf",
    "danger",
    "trick",
    "rescue",
    "discover",
    "threat",
    "trap",
)


def select_landscape_intro_scene(
    pages: list[Any],
    panels_by_page: dict[str, list[Any]],
) -> Any:
    """Choose the strongest confirmed story hook instead of a fixed opening page."""
    if not pages:
        raise CoverContractError("cover_scene_missing")

    def value(item: Any, key: str, default: Any = "") -> Any:
        return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)

    def score(page: Any) -> tuple[int, int, int]:
        page_id = str(value(page, "comic_page_id"))
        actions = " ".join(str(value(panel, "action")) for panel in panels_by_page.get(page_id, []))
        lowered = actions.casefold()
        hook_hits = sum(1 for term in _HOOK_TERMS if term.casefold() in lowered)
        character_count = sum(
            len(value(panel, "character_ids_json", []) or []) for panel in panels_by_page.get(page_id, [])
        )
        page_no = int(value(page, "page_no", 0) or 0)
        return hook_hits, character_count, page_no

    return max(pages, key=score)


def _page(session, *, episode_id: str, visual_version_id: str, opening: bool = False) -> FairyTaleComicPage:
    pages = session.scalars(
        select(FairyTaleComicPage)
        .where(
            FairyTaleComicPage.episode_id == episode_id,
            FairyTaleComicPage.visual_version_id == visual_version_id,
            FairyTaleComicPage.status == "confirmed",
        )
        .order_by(FairyTaleComicPage.page_no.asc() if opening else FairyTaleComicPage.page_no.desc())
    ).all()
    if not pages:
        raise CoverContractError("cover_scene_missing")
    # The last confirmed scene is generally the highest available dramatic beat;
    # its persisted character contract remains the authority.
    return pages[0]


def _render_with_copy(raw: bytes, *, size: tuple[int, int], image_format: str) -> bytes:
    with Image.open(BytesIO(raw)) as source:
        image = source.convert("RGB")
    if image.size != size:
        # Some compatible image gateways ignore the requested output size. This
        # preserves the independently generated composition without cropping it.
        background = ImageOps.fit(image, size, method=Image.Resampling.LANCZOS).filter(
            ImageFilter.GaussianBlur(radius=18)
        )
        foreground = ImageOps.contain(image, size, method=Image.Resampling.LANCZOS)
        background.paste(foreground, ((size[0] - foreground.width) // 2, (size[1] - foreground.height) // 2))
        image = background
    output = BytesIO()
    image.save(output, format=image_format, quality=92)
    return output.getvalue()


def generate_fairy_tale_covers(
    session,
    *,
    project_id: str,
    visual_version_id: str,
    episode_id: str,
    chapter_key: str | None = None,
    chapter_run_id: str | None = None,
    provider: ComicImageProvider | None = None,
    force_landscape_regeneration: bool = False,
) -> CoverGenerationResult:
    provider = provider or _default_image_provider_with_reference
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.project_id == project_id,
            FairyTaleVisualVersion.status == "approved",
        )
    )
    if visual is None:
        raise CoverContractError("cover_visual_version_unapproved")
    existing: dict[str, PicturebookAsset] = {}
    for asset in session.scalars(
        select(PicturebookAsset).where(PicturebookAsset.project_id == project_id).order_by(PicturebookAsset.id.desc())
    ).all():
        metadata = asset.asset_metadata or {}
        kind = str(metadata.get("cover_kind") or "")
        if (
            metadata.get("asset_role") != "fairy_tale_cover"
            or metadata.get("visual_version_id") != visual_version_id
            or metadata.get("episode_id") != episode_id
            or kind not in {"landscape_opening", "portrait_platform"}
            or kind in existing
        ):
            continue
        try:
            with Image.open(asset.path) as image:
                valid_size = image.size in {(1920, 1080), (1080, 1920)}
        except (OSError, ValueError):
            valid_size = False
        if valid_size:
            existing[kind] = asset
    if force_landscape_regeneration:
        existing.pop("landscape_opening", None)
    if {"landscape_opening", "portrait_platform"}.issubset(existing):
        landscape = existing["landscape_opening"]
        references = list((landscape.asset_metadata or {}).get("reference_asset_ids") or [])
        return CoverGenerationResult(
            landscape_asset_id=landscape.asset_id,
            portrait_asset_id=existing["portrait_platform"].asset_id,
            selected_page_id=str((landscape.asset_metadata or {}).get("selected_storyboard_page_id") or ""),
            reference_asset_ids=references,
        )
    pages = session.scalars(
        select(FairyTaleComicPage)
        .where(
            FairyTaleComicPage.episode_id == episode_id,
            FairyTaleComicPage.visual_version_id == visual_version_id,
            FairyTaleComicPage.status == "confirmed",
        )
        .order_by(FairyTaleComicPage.page_no.asc())
    ).all()
    panels = session.scalars(
        select(FairyTaleComicPanel).where(FairyTaleComicPanel.comic_page_id.in_([item.comic_page_id for item in pages]))
    ).all()
    panels_by_page: dict[str, list[FairyTaleComicPanel]] = {}
    for panel in panels:
        panels_by_page.setdefault(panel.comic_page_id, []).append(panel)
    opening_page = select_landscape_intro_scene(pages, panels_by_page)
    portrait_page = pages[-1]
    project = session.scalar(select(PicturebookProject).where(PicturebookProject.project_id == project_id))
    if project is None:
        raise CoverContractError("cover_project_missing")
    requested_chapter_key = str(chapter_key or "")
    requested_chapter_run_id = str(chapter_run_id or "")
    if bool(requested_chapter_key) != bool(requested_chapter_run_id):
        raise CoverContractError("cover_chapter_context_incomplete")
    if requested_chapter_run_id:
        chapter_run = session.scalar(
            select(StorySeriesChapterRun).where(
                StorySeriesChapterRun.run_id == requested_chapter_run_id,
                StorySeriesChapterRun.project_id == project_id,
            )
        )
        if chapter_run is None or chapter_run.chapter_key != requested_chapter_key:
            raise CoverContractError("cover_chapter_context_invalid")
        if chapter_run.episode_id and chapter_run.episode_id != episode_id:
            raise CoverContractError("cover_chapter_context_invalid")
        if chapter_run.visual_version_id and chapter_run.visual_version_id != visual_version_id:
            raise CoverContractError("cover_chapter_visual_version_mismatch")
        chapter_key = requested_chapter_key
        chapter_run_id = requested_chapter_run_id
    else:
        chapter_key = str((project.story_brief or {}).get("source_id") or "")
        chapter_run_id = None
    chapter_beat: dict[str, Any] | None = None
    if chapter_key.startswith("odyssey-"):
        adaptation = session.scalar(
            select(StoryAdaptationRecord)
            .where(
                StoryAdaptationRecord.project_id == project_id,
                StoryAdaptationRecord.source_id == chapter_key,
                StoryAdaptationRecord.status == "confirmed",
            )
            .order_by(StoryAdaptationRecord.version.desc())
        )
        chapter_beat = select_chapter_story_beat(
            chapter_key, list((adaptation.narrative_beats_json if adaptation else []) or [])
        )
    # Project title is the reliable source; Emperor-specific hook is retained for its agreed cover.
    title = str((project.story_brief or {}).get("source_title_zh") or project.title or "童话故事").replace(
        "童话漫画-", "", 1
    )
    hook = ["皇帝竟然没穿衣服？", "全城的人为什么都不敢说真话？"] if title == "皇帝的新装" else []
    generated: dict[str, str] = {kind: asset.asset_id for kind, asset in existing.items()}
    result_references: list[str] = []
    for kind, size, image_format, extension, scene_page in (
        ("landscape_opening", (1920, 1080), "PNG", "png", opening_page),
        ("portrait_platform", (1080, 1920), "JPEG", "jpg", portrait_page),
    ):
        if kind in existing:
            continue
        normalize_comic_page_character_ids(session, scene_page)
        contract = resolve_page_character_contract(session, scene_page)
        if chapter_key.startswith("odyssey-"):
            required_forms = set(get_odyssey_chapter(chapter_key).required_forms)
            chapter_reference_ids = [
                str(value)
                for sheet in session.scalars(
                    select(FairyTaleCharacterDesignSheet).where(
                        FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id,
                        FairyTaleCharacterDesignSheet.status == "approved",
                    )
                )
                if (sheet.character_id, sheet.form_key) in required_forms
                for value in (sheet.asset_ids_json or {}).values()
                if isinstance(value, str)
            ]
            references = validate_chapter_cover_references(
                session,
                project_id=project_id,
                visual_version_id=visual_version_id,
                chapter_key=chapter_key,
                reference_asset_ids=chapter_reference_ids,
            )
            missing = []
        else:
            references, missing = _character_reference_assets(
                session,
                project_id=project_id,
                visual=visual,
                needed=set(contract["reference_character_ids"]),
                reference_forms=contract["required_character_forms"],
            )
        if missing or not references:
            raise CoverContractError("cover_reference_missing: " + "、".join(missing))
        reference_paths = [str(item["path"] if isinstance(item, dict) else item.path) for item in references]
        result_references = [str(item["asset_id"] if isinstance(item, dict) else item.asset_id) for item in references]
        if chapter_key.startswith("odyssey-"):
            chapter_request = build_chapter_cover_request(
                chapter_key=chapter_key,
                chapter_run_id=chapter_run_id,
                visual_version_id=visual_version_id,
                reference_assets=references,
            )
            prompt = json.dumps(
                {
                    "kind": "fairy_tale_platform_cover",
                    "style": visual.style_preset,
                    "chapter_key": chapter_request.chapter_key,
                    "chapter_run_id": chapter_request.chapter_run_id,
                    "visual_version_id": chapter_request.visual_version_id,
                    "chapter_fact_prompt": chapter_request.prompt,
                    "chapter_beat": chapter_beat,
                    "negative_prompt": chapter_request.negative_prompt,
                    "reference_asset_ids": chapter_request.reference_asset_ids,
                    "requirements": [
                        "strict character reference identity",
                        "no text",
                        "no logos",
                        "no watermark",
                        "keep every head fully visible",
                        "keep faces and upper bodies inside the central 70 percent safe area",
                    ],
                },
                ensure_ascii=False,
            )
        else:
            prompt = json.dumps(
                {
                    "kind": "fairy_tale_platform_cover",
                    "style": visual.style_preset,
                    "characters": contract["reference_character_ids"],
                    "references": references,
                    "requirements": [
                        "strict character reference identity",
                        "no text",
                        "no logos",
                        "no watermark",
                        "keep every head fully visible",
                        "keep faces and upper bodies inside the central 70 percent safe area",
                    ],
                },
                ensure_ascii=False,
            )
        scene_actions = [panel.action for panel in panels_by_page.get(scene_page.comic_page_id, []) if panel.action]
        aspect_prompt = {
            "landscape_opening": "single full-bleed 16:9 story hook illustration showing one continuous dramatic moment with visible character action; no comic panels, no grid, no collage, no split screen, no storyboard layout, and no borders",
            "portrait_platform": "vertical social cover composition, full bodies and heads visible with generous top margin",
        }[kind]
        request_prompt = json.dumps(
            {
                "base": json.loads(prompt),
                "scene_page": scene_page.comic_page_id,
                "scene_actions": scene_actions,
                "aspect_direction": aspect_prompt,
            },
            ensure_ascii=False,
        )
        raw = _call_provider(
            provider,
            request_prompt,
            reference_image_path=reference_paths[0],
            reference_image_paths=reference_paths,
            size=f"{size[0]}x{size[1]}",
        )
        rendered = _render_with_copy(raw, size=size, image_format=image_format)
        filename = (
            f"{kind}-regenerated.{extension}"
            if kind == "landscape_opening" and force_landscape_regeneration
            else f"{kind}.{extension}"
        )
        stored = write_project_file(project_id, f"covers/v{visual.version_no}/{episode_id}/{filename}", rendered)
        asset = create_picturebook_asset(
            session,
            project_id=project_id,
            asset_type=AssetType.IMAGE,
            path=str(stored.path),
            mime_type=f"image/{extension}",
            provider="image_provider",
            prompt=prompt,
            metadata={
                "asset_role": "fairy_tale_cover",
                "cover_kind": kind,
                "reference_asset_ids": result_references,
                "selected_storyboard_page_id": scene_page.comic_page_id,
                "cover_scene_reason": "highest_story_hook"
                if kind == "landscape_opening"
                else "highest_confirmed_conflict",
                "visual_version_id": visual_version_id,
                "episode_id": episode_id,
                "aspect_ratio": f"{size[0]}:{size[1]}",
                "image_width": size[0],
                "image_height": size[1],
                "overlay_text": False,
                "cover_title": title,
                "cover_copy": hook,
                "chapter_key": chapter_key or None,
                "chapter_run_id": chapter_run_id,
            },
        )
        generated[kind] = asset.asset_id
    session.flush()
    landscape = session.scalar(
        select(PicturebookAsset).where(PicturebookAsset.asset_id == generated["landscape_opening"])
    )
    references = result_references or list((landscape.asset_metadata or {}).get("reference_asset_ids") or [])
    return CoverGenerationResult(
        generated["landscape_opening"], generated["portrait_platform"], opening_page.comic_page_id, references
    )
