"""Planning and confirmation gates for versioned fairy-tale comic pages.

This module intentionally does not call image or TTS providers.  It persists a
reviewable plan first so media work can only consume human-confirmed input.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import re
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.character_design_prompts import character_kind, identity_locks
from taletoon.picturebook.comic_text_quality import validate_chinese_track, validate_english_track
from taletoon.picturebook.fairy_tale_models import CharacterAppearance, ComicPageDraft, ComicPageStatus
from taletoon.picturebook.image_pipeline import ComicImageContractError
from taletoon.picturebook.repositories import create_picturebook_asset
from taletoon.picturebook.visual_style import COMIC_STYLE_PRESETS

STYLE_PRESETS = COMIC_STYLE_PRESETS

LEGACY_CHARACTER_VIEW_KEYS = {"front", "side", "back"}
_CHARACTER_NAME_STOP_WORDS = {"the", "of", "and", "a", "an", "to", "in", "on", "for"}
_CHARACTER_ID_TOKEN_ALIASES = {
    "elder": "eldest",
    "eldest": "eldest",
    "haroun": "harun",
    "raschid": "rashid",
    "weaver": "tricksters",
    "weavers": "tricksters",
}
_CHARACTER_ID_ROLE_PREFIXES = {"caliph", "char", "king", "queen", "prince", "princess", "sir", "lady"}


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _forms(character: dict[str, Any]) -> list[str]:
    """Frog/prince is a single identity with explicit forms, not two people."""
    explicit = [str(item).strip() for item in (character.get("forms") or []) if str(item).strip()]
    if character.get("form_key"):
        explicit.append(str(character["form_key"]).strip())
    if explicit:
        return list(dict.fromkeys(explicit))
    raw = " ".join(str(character.get(k, "")) for k in ("character_id", "name", "role")).lower()
    return ["frog", "prince"] if "frog" in raw and "prince" in raw else ["default"]


def frame_visual_hint(frame: Any) -> dict[str, Any]:
    """Shot, setting, mood and key props of a storyboard frame, for the page image prompt."""
    raw_props = getattr(frame, "props_json", None)
    props = []
    for item in raw_props if isinstance(raw_props, list) else []:
        text = str(item.get("name") or item.get("prop") or "") if isinstance(item, dict) else str(item)
        if text.strip():
            props.append(text.strip())
    hint = {
        "shot": str(getattr(frame, "camera_direction", "") or "").strip(),
        "location": str(getattr(frame, "location", "") or "").strip(),
        "mood": str(getattr(frame, "emotional_state", "") or "").strip(),
        "props": props[:4],
    }
    return {key: value for key, value in hint.items() if value}


def create_visual_version(
    session: Session,
    *,
    project_id: str,
    adaptation_id: str,
    characters: list[dict[str, Any]],
    style_preset: str,
    visual_style: str = "",
    character_visual_direction: str = "",
    reference_report_id: str | None = None,
    required_forms: list[dict[str, str]] | None = None,
) -> FairyTaleVisualVersion:
    if style_preset not in STYLE_PRESETS:
        raise ValueError("不支持的童话漫画画风")
    previous = session.scalars(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.project_id == project_id)
        .order_by(FairyTaleVisualVersion.version_no.desc())
    ).first()
    if previous and previous.status == "approved":
        previous.status = "superseded"
    version = FairyTaleVisualVersion(
        visual_version_id=_id("vv"),
        project_id=project_id,
        adaptation_id=adaptation_id,
        version_no=(previous.version_no + 1 if previous else 1),
        style_preset=style_preset,
        parent_visual_version_id=previous.visual_version_id if previous else None,
        design_spec_json={
            "style_preset": style_preset,
            "aspect_ratio": "16:9",
            "visual_style": visual_style,
            "character_visual_direction": character_visual_direction,
            "reference_report_id": reference_report_id,
            "transient_character_ids": sorted(
                {
                    str(character.get("character_id") or "").strip()
                    for character in characters
                    if not bool(character.get("is_recurring", True))
                    and str(character.get("character_id") or "").strip()
                }
            ),
        },
    )
    session.add(version)
    requested_forms: dict[str, set[str]] = {}
    for item in required_forms or []:
        character_id = str(item.get("character_id") or "").strip()
        form_key = str(item.get("form_key") or "").strip()
        if character_id and form_key:
            requested_forms.setdefault(character_id, set()).add(form_key)
    for character in characters:
        character = dict(character)
        character_id = str(character.get("character_id") or "").strip()
        if not character_id or not bool(character.get("is_recurring", True)):
            continue
        character["forms"] = list(dict.fromkeys(_forms(character) + sorted(requested_forms.get(character_id, set()))))
        for form_key in _forms(character):
            appearance = CharacterAppearance.model_validate(character.get("appearance") or {})
            kind = character_kind(character, appearance)
            spec = {
                "name": character.get("name", character_id),
                "role": character.get("role", ""),
                "goal": character.get("goal", ""),
                "views": ["front", "side", "back"],
                "kind": kind,
                "appearance": appearance.model_dump(),
                "wardrobe": appearance.outfit,
                "props": list(appearance.signature_props),
                "palette": list(appearance.palette),
                "forbidden_changes": list(identity_locks(kind)),
                "form_key": form_key,
                "visual_style": visual_style,
                "character_visual_direction": character_visual_direction,
                "reference_report_id": reference_report_id,
            }
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=_id("sheet"),
                    visual_version_id=version.visual_version_id,
                    character_id=character_id,
                    form_key=form_key,
                    is_recurring=True,
                    design_spec_json=spec,
                    asset_ids_json={},
                    status="draft",
                )
            )
    session.flush()
    inherit_character_design_assets(session, version.visual_version_id)
    return version


def inherit_character_design_assets(session: Session, visual_version_id: str) -> int:
    """Carry forward matching parent turnaround files without reusing old metadata."""
    version = session.scalar(
        select(FairyTaleVisualVersion).where(FairyTaleVisualVersion.visual_version_id == visual_version_id)
    )
    if version is None or not version.parent_visual_version_id:
        return 0
    parent_sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == version.parent_visual_version_id
        )
    ).all()
    parent_by_key = {(sheet.character_id, sheet.form_key): sheet for sheet in parent_sheets}
    copied = 0
    for sheet in session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id
        )
    ).all():
        if sheet.asset_ids_json:
            continue
        parent = parent_by_key.get((sheet.character_id, sheet.form_key))
        if parent is None:
            continue
        inherited_ids: dict[str, str] = {}
        for view, asset_id in (parent.asset_ids_json or {}).items():
            asset = (
                session.query(PicturebookAsset)
                .filter_by(asset_id=asset_id, project_id=version.project_id)
                .one_or_none()
            )
            if asset is None or not Path(asset.path).is_file():
                continue
            copied_asset = create_picturebook_asset(
                session,
                project_id=version.project_id,
                asset_type=asset.asset_type,
                path=asset.path,
                mime_type=asset.mime_type or "application/octet-stream",
                provider=asset.provider,
                model_name=asset.model_name,
                prompt=asset.prompt,
                metadata={
                    **(asset.asset_metadata or {}),
                    "adaptation_id": version.adaptation_id,
                    "visual_version_id": version.visual_version_id,
                    "inherited_from_asset_id": asset.asset_id,
                },
            )
            inherited_ids[view] = copied_asset.asset_id
        if inherited_ids:
            sheet.asset_ids_json = inherited_ids
            sheet.status = "ready_for_review"
            copied += 1
    session.flush()
    return copied


def approve_visual_version(session: Session, visual_version_id: str) -> FairyTaleVisualVersion:
    version = session.scalar(
        select(FairyTaleVisualVersion).where(FairyTaleVisualVersion.visual_version_id == visual_version_id)
    )
    if version is None:
        raise ValueError("角色视觉版本不存在")
    sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id
        )
    ).all()
    if not sheets:
        raise ValueError("角色设定板为空，不能确认")
    missing = []
    for sheet in sheets:
        if not sheet.is_recurring:
            continue
        keys = set((sheet.asset_ids_json or {}).keys())
        if "sheet" in keys or LEGACY_CHARACTER_VIEW_KEYS <= keys:
            continue
        missing.append(f"{sheet.character_id}/{sheet.form_key}")
    if missing:
        raise ValueError("角色设定板缺少三视图资产，不能确认：" + "、".join(missing))
    version.status = "approved"
    version.approved_at = datetime.now(UTC)
    for sheet in sheets:
        sheet.status = "approved"
    session.flush()
    return version


def _rects(count: int) -> list[dict[str, float]]:
    return [
        {"x": 0.0, "y": round(index / count, 4), "width": 1.0, "height": round(1 / count, 4)} for index in range(count)
    ]


def _quad_rects() -> list[dict[str, float]]:
    """Four physical 16:9 cells on a 16:9 canvas, in reading order."""
    return [
        {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5},
        {"x": 0.5, "y": 0.0, "width": 0.5, "height": 0.5},
        {"x": 0.0, "y": 0.5, "width": 0.5, "height": 0.5},
        {"x": 0.5, "y": 0.5, "width": 0.5, "height": 0.5},
    ]


def _bilingual(frame: StoryboardFrameRecord) -> tuple[str, str]:
    english = validate_english_track(
        frame.narration or frame.subtitle_text or "",
        field_name=f"第 {frame.frame_no} 个分镜英文字幕或配音文本",
    )
    try:
        chinese = validate_chinese_track(
            str((frame.quality_checks_json or {}).get("subtitle_zh", "")),
            field_name=f"第 {frame.frame_no} 个分镜中文字幕",
        )
    except ValueError as exc:
        raise ValueError(f"第 {frame.frame_no} 个分镜缺少中文释义，不能生成漫画页规划") from exc
    return english, chinese


def _character_name_tokens(value: object) -> set[str]:
    return {
        token.casefold()
        for token in re.findall(r"[a-z0-9]+", str(value or ""))
        if token.casefold() not in _CHARACTER_NAME_STOP_WORDS
    }


def _character_id_alias_keys(value: object) -> tuple[tuple[str, ...], ...]:
    tokens = tuple(token.casefold() for token in re.findall(r"[a-z0-9]+", str(value or ""), flags=re.IGNORECASE))
    if not tokens:
        return ()
    normalized = tuple(_CHARACTER_ID_TOKEN_ALIASES.get(token, token) for token in tokens)
    reduced = normalized[1:] if len(normalized) > 1 and normalized[0] in _CHARACTER_ID_ROLE_PREFIXES else normalized
    return tuple(dict.fromkeys(key for key in (normalized, reduced) if key))


def _canonical_character_id(item: dict[str, Any], sheets: list[FairyTaleCharacterDesignSheet]) -> str:
    raw_id = str(item.get("character_id") or "").strip()
    if not raw_id:
        return raw_id
    known_ids = {sheet.character_id for sheet in sheets}
    if raw_id in known_ids:
        return raw_id
    raw_alias_keys = _character_id_alias_keys(raw_id)
    alias_matches = {
        sheet.character_id
        for sheet in sheets
        if raw_alias_keys and set(raw_alias_keys) & set(_character_id_alias_keys(sheet.character_id))
    }
    if len(alias_matches) == 1:
        return next(iter(alias_matches))

    name = str(item.get("name") or "").strip()
    if not name:
        return raw_id
    normalized_name = name.casefold()
    exact = []
    scored: list[tuple[int, str]] = []
    item_tokens = _character_name_tokens(name)
    for sheet in sheets:
        spec = sheet.design_spec_json or {}
        sheet_name = str(spec.get("name") or "").strip()
        if sheet_name.casefold() == normalized_name:
            exact.append(sheet.character_id)
            continue
        overlap = len(item_tokens & _character_name_tokens(sheet_name))
        if overlap:
            scored.append((overlap, sheet.character_id))
    if exact:
        return exact[0]
    if scored:
        best_score = max(score for score, _ in scored)
        best_ids = {character_id for score, character_id in scored if score == best_score}
        if len(best_ids) == 1:
            return next(iter(best_ids))
    return raw_id


def canonical_character_ids(
    items: list[dict[str, Any]] | None,
    sheets: list[FairyTaleCharacterDesignSheet],
    *,
    include_unknown: bool = True,
) -> list[str]:
    """Resolve planner aliases such as char_1 to approved visual character IDs."""
    result: list[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        character_id = _canonical_character_id(item, sheets)
        if not include_unknown and character_id not in {sheet.character_id for sheet in sheets}:
            continue
        if character_id and character_id not in result:
            result.append(character_id)
    return result


def canonicalize_character_contract(
    contract: dict[str, Any],
    sheets: list[FairyTaleCharacterDesignSheet],
    *,
    allowed_character_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Rewrite known planner aliases in a persisted character contract."""
    normalized = dict(contract)
    for field in ("required_character_ids", "forbidden_character_ids", "named_actor_ids"):
        values = normalized.get(field)
        if not isinstance(values, list):
            continue
        canonical = canonical_character_ids(
            [{"character_id": value} for value in values],
            sheets,
            include_unknown=True,
        )
        known_ids = {sheet.character_id for sheet in sheets} | set(allowed_character_ids or set())
        if any(character_id not in known_ids for character_id in canonical):
            raise ComicImageContractError("character_contract_invalid")
        normalized[field] = canonical
    forms = normalized.get("required_character_forms")
    required = normalized.get("required_character_ids")
    if isinstance(forms, dict) and isinstance(required, list):
        normalized["required_character_forms"] = {
            character_id: str(forms.get(character_id) or forms.get(raw_id) or "").strip()
            for raw_id, character_id in zip(
                contract.get("required_character_ids") or [],
                required,
                strict=False,
            )
            if str(forms.get(character_id) or forms.get(raw_id) or "").strip()
        }
    return normalized


def canonical_comic_pages(pages: list[FairyTaleComicPage]) -> list[FairyTaleComicPage]:
    """Select one logical page per number without deleting legacy duplicates."""
    grouped: dict[int, list[FairyTaleComicPage]] = {}
    for page in pages:
        grouped.setdefault(page.page_no, []).append(page)
    selected: list[FairyTaleComicPage] = []
    for page_no in sorted(grouped):
        candidates = grouped[page_no]
        selected.append(
            min(
                candidates,
                key=lambda page: (
                    0 if page.image_asset_id else 1,
                    0 if page.status == ComicPageStatus.PRODUCED.value else 1,
                    0 if page.status == ComicPageStatus.CONFIRMED.value else 1,
                    page.id,
                ),
            )
        )
    return selected


def list_canonical_comic_pages(
    session: Session,
    *,
    episode_id: str,
    visual_version_id: str,
    status: str | None = None,
) -> list[FairyTaleComicPage]:
    query = (
        select(FairyTaleComicPage)
        .where(
            FairyTaleComicPage.episode_id == episode_id,
            FairyTaleComicPage.visual_version_id == visual_version_id,
        )
        .order_by(FairyTaleComicPage.page_no, FairyTaleComicPage.id)
    )
    if status is not None:
        query = query.where(FairyTaleComicPage.status == status)
    return canonical_comic_pages(session.scalars(query).all())


def normalize_comic_page_character_ids(session: Session, page: FairyTaleComicPage) -> int:
    """Repair persisted generic IDs before media production consumes a page."""
    visual_sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == page.visual_version_id,
        )
    ).all()
    if not visual_sheets:
        return 0
    if (
        session.scalar(
            select(StoryEpisodeRecord).where(
                StoryEpisodeRecord.episode_id == page.episode_id,
            )
        )
        is None
    ):
        return 0
    frames = session.scalars(
        select(StoryboardFrameRecord)
        .where(
            StoryboardFrameRecord.episode_id == page.episode_id,
        )
        .order_by(StoryboardFrameRecord.frame_no)
    ).all()
    frame_offset = 0
    group: list[StoryboardFrameRecord] = []
    for candidate in list_canonical_comic_pages(
        session,
        episode_id=page.episode_id,
        visual_version_id=page.visual_version_id,
    ):
        candidate_panels = session.scalars(
            select(FairyTaleComicPanel)
            .where(
                FairyTaleComicPanel.comic_page_id == candidate.comic_page_id,
            )
            .order_by(FairyTaleComicPanel.panel_no)
        ).all()
        if candidate.comic_page_id == page.comic_page_id:
            group = frames[frame_offset : frame_offset + len(candidate_panels)]
            break
        frame_offset += len(candidate_panels)
    panels = session.scalars(
        select(FairyTaleComicPanel)
        .where(
            FairyTaleComicPanel.comic_page_id == page.comic_page_id,
        )
        .order_by(FairyTaleComicPanel.panel_no)
    ).all()
    if not group and panels:
        # A legacy page may not be returned by the canonical-page query while
        # its persisted panel and storyboard records remain usable for repair.
        group = frames[: len(panels)]
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == page.visual_version_id,
        )
    )
    transient_ids = {
        str(character_id).strip()
        for character_id in ((visual.design_spec_json or {}).get("transient_character_ids", []) if visual else [])
        if str(character_id).strip()
    }
    changed = 0
    for panel, frame in zip(panels, group, strict=False):
        raw_contract = dict((frame.quality_checks_json or {}).get("character_contract") or {})
        contract = canonicalize_character_contract(
            raw_contract,
            visual_sheets,
            allowed_character_ids=transient_ids,
        )
        required = contract.get("required_character_ids")
        structured = canonical_character_ids(
            frame.characters_on_screen_json,
            visual_sheets,
            include_unknown=False,
        )
        if isinstance(required, list) and (required or not structured):
            # The reviewed contract is authoritative. characters_on_screen may
            # contain planner-visible context actors that this panel forbids.
            resolved = [
                character_id
                for character_id in required
                if character_id in {sheet.character_id for sheet in visual_sheets} | transient_ids
                and character_id not in set(contract.get("forbidden_character_ids") or [])
            ]
        else:
            # Some pages were persisted with an empty contract by the earlier
            # character-free compatibility change. Recover only structured,
            # approved storyboard actors; never infer IDs from prose.
            resolved = [
                character_id
                for character_id in structured
                if character_id not in set(contract.get("forbidden_character_ids") or [])
            ]
        if resolved and resolved != (panel.character_ids_json or []):
            panel.character_ids_json = resolved
            changed += 1
    if changed:
        session.flush()
    return changed


def resolve_page_character_contract(session: Session, page: FairyTaleComicPage) -> dict[str, Any]:
    """Resolve the page's persisted character contract without guessing from prose.

    New pages persist the planner contract under ``character_contract``. Older
    pages have only ``character_ids_json``; those remain readable through a
    compatibility path and are marked as legacy for diagnostics.
    """
    panels = session.scalars(
        select(FairyTaleComicPanel)
        .where(
            FairyTaleComicPanel.comic_page_id == page.comic_page_id,
        )
        .order_by(FairyTaleComicPanel.panel_no)
    ).all()
    required: list[str] = []
    common_forbidden: set[str] | None = None
    panel_contracts: list[dict[str, Any]] = []
    forms: dict[str, str] = {}
    legacy = False
    visual_sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == page.visual_version_id,
        )
    ).all()
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == page.visual_version_id,
        )
    )
    transient_ids = {
        str(character_id).strip()
        for character_id in ((visual.design_spec_json or {}).get("transient_character_ids", []) if visual else [])
        if str(character_id).strip()
    }
    for panel in panels:
        state = panel.state_snapshot_json or {}
        nested = state.get("character_contract") if isinstance(state, dict) else None
        contract = nested if isinstance(nested, dict) else state if isinstance(state, dict) else {}
        has_explicit_contract = isinstance(contract, dict) and isinstance(contract.get("required_character_ids"), list)
        contract = (
            canonicalize_character_contract(
                contract,
                visual_sheets,
                allowed_character_ids=transient_ids,
            )
            if visual_sheets
            else dict(contract)
        )
        panel_required = contract.get("required_character_ids")
        if not isinstance(panel_required, list):
            legacy = True
            panel_required = panel.character_ids_json or []
        known_character_ids = {sheet.character_id for sheet in visual_sheets} | transient_ids
        structured_panel_ids = (
            canonical_character_ids(
                [{"character_id": character_id} for character_id in panel.character_ids_json or []],
                visual_sheets,
                include_unknown=True,
            )
            if visual_sheets
            else [
                str(character_id).strip()
                for character_id in panel.character_ids_json or []
                if str(character_id).strip()
            ]
        )
        if known_character_ids and any(
            character_id not in known_character_ids for character_id in structured_panel_ids
        ):
            raise ComicImageContractError("character_contract_invalid")
        if not has_explicit_contract:
            panel_required = structured_panel_ids
        elif not panel_required and any(character_id not in panel_required for character_id in structured_panel_ids):
            # The panel's canonical IDs originate from characters_on_screen,
            # after approved aliases have been resolved. They are safe to use
            # here and prevent an incomplete persisted contract from silently
            # dropping reference inputs.
            legacy = True
            panel_required = [
                *panel_required,
                *(character_id for character_id in structured_panel_ids if character_id not in panel_required),
            ]
        panel_forbidden = contract.get("forbidden_character_ids") or []
        if not isinstance(panel_forbidden, list):
            raise ComicImageContractError("character_contract_invalid")
        panel_forms = contract.get("required_character_forms") or {}
        if not isinstance(panel_forms, dict):
            raise ComicImageContractError("character_contract_invalid")
        normalized_panel_required: list[str] = []
        for character_id in panel_required:
            normalized = str(character_id).strip()
            if not normalized:
                raise ComicImageContractError("character_contract_invalid")
            if normalized not in normalized_panel_required:
                normalized_panel_required.append(normalized)
            if normalized not in required:
                required.append(normalized)
            form_key = str(panel_forms.get(normalized) or "").strip()
            if form_key:
                previous = forms.get(normalized)
                if previous and previous != form_key:
                    raise ComicImageContractError("character_contract_invalid")
                forms[normalized] = form_key
        normalized_panel_forbidden = sorted(
            {str(character_id).strip() for character_id in panel_forbidden if str(character_id).strip()}
        )
        if set(normalized_panel_required) & set(normalized_panel_forbidden):
            raise ComicImageContractError("character_contract_invalid")
        panel_contract = {
            "panel_no": panel.panel_no,
            "required_character_ids": normalized_panel_required,
            "forbidden_character_ids": normalized_panel_forbidden,
        }
        if transient_ids:
            panel_contract["reference_character_ids"] = [
                character_id for character_id in normalized_panel_required if character_id not in transient_ids
            ]
        panel_contracts.append(panel_contract)
        panel_forbidden_set = set(normalized_panel_forbidden)
        common_forbidden = panel_forbidden_set if common_forbidden is None else common_forbidden & panel_forbidden_set
    return {
        "required_character_ids": required,
        "reference_character_ids": [character_id for character_id in required if character_id not in transient_ids],
        # A page-level exclusion is meaningful only when every panel forbids
        # the character. Panel-specific exclusions remain below for the image
        # model and must not conflict with later panels in the same page.
        "forbidden_character_ids": sorted(common_forbidden or set()),
        "required_character_forms": forms,
        "panel_character_contracts": panel_contracts,
        "legacy": legacy,
    }


def fill_missing_chinese_subtitles(
    session: Session,
    *,
    adaptation_id: str,
    translate: Any,
) -> None:
    """Fill only missing Chinese glosses before the reviewable comic plan is saved.

    Translation is deliberately separate from image production: malformed model
    output fails the planning request rather than leaving English in the Chinese
    field or silently creating an unusable media plan.
    """
    frames = session.scalars(
        select(StoryboardFrameRecord)
        .join(StoryEpisodeRecord, StoryEpisodeRecord.episode_id == StoryboardFrameRecord.episode_id)
        .where(StoryEpisodeRecord.adaptation_id == adaptation_id)
        .order_by(StoryEpisodeRecord.episode_no, StoryboardFrameRecord.frame_no)
    ).all()
    missing = [frame for frame in frames if not str((frame.quality_checks_json or {}).get("subtitle_zh", "")).strip()]
    if not missing:
        return
    payload = [
        {"frame_id": frame.frame_id, "english": (frame.narration or frame.subtitle_text or "").strip()}
        for frame in missing
    ]
    result = translate(payload)
    items = result.get("items") if isinstance(result, dict) else None
    translations = {
        str(item.get("frame_id")): str(item.get("subtitle_zh") or "").strip()
        for item in (items or [])
        if isinstance(item, dict) and str(item.get("subtitle_zh") or "").strip()
    }
    if len(translations) != len(missing):
        raise ValueError("中文释义生成结果不完整，不能生成漫画页规划")
    for frame in missing:
        chinese = translations.get(frame.frame_id, "")
        if not chinese or chinese == (frame.narration or frame.subtitle_text or "").strip():
            raise ValueError(f"第 {frame.frame_no} 个分镜的中文释义无效")
        frame.quality_checks_json = dict(frame.quality_checks_json or {}, subtitle_zh=chinese)
    session.flush()


def rewrite_chinese_subtitles(
    session: Session,
    *,
    adaptation_id: str,
    rewrite: Any,
) -> None:
    """Replace every new-production Chinese narration line from its fact-backed frame."""
    frames = session.scalars(
        select(StoryboardFrameRecord)
        .join(StoryEpisodeRecord, StoryEpisodeRecord.episode_id == StoryboardFrameRecord.episode_id)
        .where(StoryEpisodeRecord.adaptation_id == adaptation_id)
        .order_by(StoryEpisodeRecord.episode_no, StoryboardFrameRecord.frame_no)
    ).all()
    payload = [
        {
            "frame_id": frame.frame_id,
            "english": (frame.narration or frame.subtitle_text or "").strip(),
            "source_fact_ids": list(frame.source_beat_ids_json or []),
            "visual_action": frame.visual_action,
            "characters": list(frame.characters_on_screen_json or []),
        }
        for frame in frames
    ]
    result = rewrite(payload)
    items = result.get("items") if isinstance(result, dict) else None
    rewritten = {
        str(item.get("frame_id")): str(item.get("subtitle_zh") or "").strip()
        for item in (items or [])
        if isinstance(item, dict)
    }
    if set(rewritten) != {frame.frame_id for frame in frames}:
        raise ValueError("中文旁白改写结果不完整，不能生成漫画页规划")
    for frame in frames:
        chinese = validate_chinese_track(rewritten[frame.frame_id], field_name=f"第 {frame.frame_no} 个分镜中文旁白")
        if chinese == (frame.narration or frame.subtitle_text or "").strip():
            raise ValueError(f"第 {frame.frame_no} 个分镜中文旁白不能保留英文原文")
        frame.quality_checks_json = dict(frame.quality_checks_json or {}, subtitle_zh=chinese)
    session.flush()


def create_comic_pages(session: Session, *, adaptation_id: str, visual_version_id: str) -> list[FairyTaleComicPage]:
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.status == "approved",
        )
    )
    if visual is None or visual.adaptation_id != adaptation_id:
        raise ValueError("角色视觉版本未确认或不属于当前故事")
    adaptation = session.scalar(
        select(StoryAdaptationRecord).where(StoryAdaptationRecord.adaptation_id == adaptation_id)
    )
    is_v3 = bool(adaptation and adaptation.story_quality_contract_version == "fairy_tale_v3")
    visual_sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id,
        )
    ).all()
    created: list[FairyTaleComicPage] = []
    episodes = session.scalars(
        select(StoryEpisodeRecord)
        .where(StoryEpisodeRecord.adaptation_id == adaptation_id)
        .order_by(StoryEpisodeRecord.episode_no)
    ).all()
    for episode in episodes:
        frames = session.scalars(
            select(StoryboardFrameRecord)
            .where(StoryboardFrameRecord.episode_id == episode.episode_id)
            .order_by(StoryboardFrameRecord.frame_no)
        ).all()
        existing = {
            page.page_no: page
            for page in list_canonical_comic_pages(
                session,
                episode_id=episode.episode_id,
                visual_version_id=visual_version_id,
            )
        }
        if is_v3:
            quad_frame_count = len(frames) - len(frames) % 4
            page_groups = [
                (frames[start : start + 4], "landscape_quad_v2", _quad_rects())
                for start in range(0, quad_frame_count, 4)
            ] + [([frame], "landscape_single_v2", _rects(1)) for frame in frames[quad_frame_count:]]
        else:
            page_groups = [
                (
                    frames[start : start + 3],
                    "vertical_triptych" if len(frames[start : start + 3]) == 3 else "stacked_double",
                    _rects(len(frames[start : start + 3])),
                )
                for start in range(0, len(frames), 3)
            ]
        for page_no, (group, layout_template, rects) in enumerate(page_groups, 1):
            # Legacy vertical pages still require at least two storyboard frames.
            if not is_v3 and len(group) < 2:
                raise ValueError(f"第 {episode.episode_no} 集末尾只有一个分镜，请先补充分镜后再规划漫画页")
            if page_no in existing:
                created.append(existing[page_no])
                continue
            page = FairyTaleComicPage(
                comic_page_id=_id("comic"),
                episode_id=episode.episode_id,
                visual_version_id=visual_version_id,
                page_no=page_no,
                layout_template=layout_template,
                canvas_aspect_ratio="16:9" if is_v3 else "9:16",
                panel_aspect_ratio="16:9" if is_v3 else "9:16",
                status="draft",
            )
            session.add(page)
            session.flush()
            created.append(page)
            for panel_no, (frame, rect) in enumerate(zip(group, rects, strict=True), 1):
                english, chinese = _bilingual(frame)
                state_snapshot = dict(frame.next_state_json or {})
                character_contract = canonicalize_character_contract(
                    dict((frame.quality_checks_json or {}).get("character_contract") or {}),
                    visual_sheets,
                    allowed_character_ids={
                        str(character_id).strip()
                        for character_id in (visual.design_spec_json or {}).get("transient_character_ids", [])
                        if str(character_id).strip()
                    },
                )
                if character_contract:
                    state_snapshot["character_contract"] = character_contract
                frame_visual = frame_visual_hint(frame)
                if frame_visual:
                    state_snapshot["frame_visual"] = frame_visual
                characters = (
                    list(character_contract.get("required_character_ids") or [])
                    if isinstance(character_contract.get("required_character_ids"), list)
                    else canonical_character_ids(
                        frame.characters_on_screen_json,
                        visual_sheets,
                        include_unknown=False,
                    )
                )
                panel = FairyTaleComicPanel(
                    panel_id=_id("panel"),
                    comic_page_id=page.comic_page_id,
                    panel_no=panel_no,
                    crop_rect_json=rect,
                    character_ids_json=characters,
                    action=frame.visual_action,
                    state_snapshot_json=state_snapshot,
                )
                session.add(panel)
                session.flush()
                session.add(
                    FairyTaleNarrativeSegment(
                        segment_id=_id("segment"),
                        panel_id=panel.panel_id,
                        segment_no=1,
                        subtitle_en=english,
                        subtitle_zh=chinese,
                        tts_text_en=english,
                        subtitle_layout_json={"position_candidates": ["bottom", "top"], "max_lines": 2},
                    )
                )
    session.flush()
    return created


def validate_comic_page(session: Session, comic_page_id: str) -> ComicPageDraft:
    page = session.scalar(select(FairyTaleComicPage).where(FairyTaleComicPage.comic_page_id == comic_page_id))
    if page is None:
        raise ValueError("漫画页不存在")
    panels = session.scalars(
        select(FairyTaleComicPanel)
        .where(FairyTaleComicPanel.comic_page_id == comic_page_id)
        .order_by(FairyTaleComicPanel.panel_no)
    ).all()
    return ComicPageDraft(
        page_no=page.page_no,
        layout_template=page.layout_template,
        panels=[
            {
                "panel_no": panel.panel_no,
                "crop_rect": panel.crop_rect_json,
                "character_ids": panel.character_ids_json,
                "action": panel.action,
                "state_snapshot": panel.state_snapshot_json,
                "segments": [
                    {
                        "subtitle_en": segment.subtitle_en,
                        "subtitle_zh": segment.subtitle_zh,
                        "tts_text_en": segment.tts_text_en,
                        "estimated_duration_ms": segment.duration_ms or 0,
                        "subtitle_layout": segment.subtitle_layout_json,
                    }
                    for segment in session.scalars(
                        select(FairyTaleNarrativeSegment)
                        .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                        .order_by(FairyTaleNarrativeSegment.segment_no)
                    ).all()
                ],
            }
            for panel in panels
        ],
    )


def confirm_comic_page(session: Session, comic_page_id: str) -> FairyTaleComicPage:
    validate_comic_page(session, comic_page_id)
    page = session.scalar(select(FairyTaleComicPage).where(FairyTaleComicPage.comic_page_id == comic_page_id))
    assert page is not None
    page.status = ComicPageStatus.CONFIRMED.value
    session.flush()
    return page
