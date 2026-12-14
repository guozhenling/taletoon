"""One-image-per-comic-page renderer for confirmed fairy-tale plans."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import inspect
from io import BytesIO
import json
import re
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw
from sqlalchemy import select

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleVisualVersion,
    PicturebookAsset,
    StoryboardFrameRecord,
)
from taletoon.picturebook.character_design_prompts import _appearance_from_spec, prompt_name
from taletoon.picturebook.comic_asset_repository import (
    comic_asset_metadata,
    comic_image_audit_metadata,
    latest_comic_asset,
)
from taletoon.picturebook.comic_page_prompt import (
    CastMember,
    PageBrief,
    PanelBrief,
    cast_names,
    render_page_prompt,
)
from taletoon.picturebook.comic_panel_service import (
    canonical_character_ids,
    frame_visual_hint,
    list_canonical_comic_pages,
    normalize_comic_page_character_ids,
    resolve_page_character_contract,
)
from taletoon.picturebook.image_pipeline import (
    PICTUREBOOK_IMAGE_MAX_ATTEMPTS,
    ComicImageContractError,
    _default_image_provider_with_reference,
    _is_retryable_image_error,
    audit_raw_comic_image,
    normalize_picturebook_frame,
    resize_comic_image_without_crop,
    resolve_comic_canvas_contract,
)
from taletoon.picturebook.repositories import create_picturebook_asset, get_picturebook_project
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.storage import write_project_file
from taletoon.picturebook.visual_style import style_description

ComicImageProvider = Callable[..., bytes]
_COMIC_LANDSCAPE_SIZE = (1920, 1080)
_COMIC_PORTRAIT_SIZE = (1080, 1920)


class ComicImageProviderError(RuntimeError):
    """Marks an upstream failure so it is recorded separately from a local audit."""


_PROVIDER_SECRET_PATTERN = re.compile(
    r"""(?ix)
    (?P<label>
        bearer\s+
        |
        ["']?(?:api[_-]?key|token|secret)["']?\s*(?:[:=]|\s+)
    )
    (?P<value>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s,;\]}]+)
    """
)


def _redact_provider_error(exc: Exception) -> str:
    return _PROVIDER_SECRET_PATTERN.sub(
        lambda match: f"{match.group('label')}[redacted]",
        str(exc),
    )


def _comic_page_target_size(page: FairyTaleComicPage) -> tuple[int, int]:
    """Normalize the stored image to the confirmed page canvas, not the legacy default."""
    if page.layout_template == "landscape_quad_v2" or page.canvas_aspect_ratio == "16:9":
        return _COMIC_LANDSCAPE_SIZE
    return _COMIC_PORTRAIT_SIZE


def _character_reference_assets(
    session,
    *,
    project_id: str,
    visual: FairyTaleVisualVersion,
    needed: set[str],
    reference_forms: dict[str, str] | None = None,
) -> tuple[list[dict], list[str]]:
    sheets = session.scalars(
        select(FairyTaleCharacterDesignSheet).where(
            FairyTaleCharacterDesignSheet.visual_version_id == visual.visual_version_id,
            FairyTaleCharacterDesignSheet.status == "approved",
        )
    ).all()
    references: list[dict] = []
    missing: list[str] = []
    sheets_by_character: dict[str, list[FairyTaleCharacterDesignSheet]] = {}
    for sheet in sheets:
        if sheet.character_id in needed:
            sheets_by_character.setdefault(sheet.character_id, []).append(sheet)
    for character_id in sorted(needed):
        requested_form = str((reference_forms or {}).get(character_id) or "").strip()
        candidates = sheets_by_character.get(character_id, [])
        if requested_form:
            candidates = [sheet for sheet in candidates if sheet.form_key == requested_form]
        elif len(candidates) > 1:
            default_candidates = [sheet for sheet in candidates if sheet.form_key == "default"]
            if len(default_candidates) == 1:
                candidates = default_candidates
        if len(candidates) != 1:
            if not candidates:
                missing.append(f"{character_id}/{requested_form or 'default'}")
            else:
                raise ComicImageContractError(
                    "character_contract_invalid",
                    f"角色参考设定板不唯一：{character_id}/{requested_form or 'default'}，候选数={len(candidates)}",
                )
            continue
        sheet = candidates[0]
        sheet_asset_id = str((sheet.asset_ids_json or {}).get("sheet") or "").strip()
        if not sheet_asset_id:
            missing.append(f"{sheet.character_id}/{sheet.form_key}")
            continue
        asset = session.scalar(
            select(PicturebookAsset).where(
                PicturebookAsset.asset_id == sheet_asset_id,
                PicturebookAsset.project_id == project_id,
            )
        )
        if asset is None:
            missing.append(f"{sheet.character_id}/{sheet.form_key}")
            continue
        references.append(
            {
                "character_id": sheet.character_id,
                "form": sheet.form_key,
                "sheet_id": sheet.sheet_id,
                "asset_id": asset.asset_id,
                "path": asset.path,
                "design": sheet.design_spec_json,
            }
        )
    return references, missing


def _prompt(
    session, page: FairyTaleComicPage, visual: FairyTaleVisualVersion, *, project_id: str
) -> tuple[str, list[dict]]:
    """Build the page's image prompt (plain English) and the reference assets it must be generated against."""
    normalize_comic_page_character_ids(session, page)
    panels = session.scalars(
        select(FairyTaleComicPanel)
        .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
        .order_by(FairyTaleComicPanel.panel_no)
    ).all()
    character_contract = resolve_page_character_contract(session, page)
    continuity_state = _resolve_page_continuity_state(session, page)
    references, missing = _character_reference_assets(
        session,
        project_id=project_id,
        visual=visual,
        needed=set(character_contract["reference_character_ids"]),
        reference_forms=character_contract["required_character_forms"],
    )
    if missing:
        raise ComicImageContractError(
            "missing_reference_sheet",
            "缺少角色参考设定图：" + "、".join(missing),
        )
    names = _prompt_names(references)

    def name_of(character_id: str) -> str:
        return names.get(character_id) or prompt_name(None, character_id)

    panel_contracts = {contract["panel_no"]: contract for contract in character_contract["panel_character_contracts"]}
    panel_briefs = []
    for panel in panels:
        contract = panel_contracts[panel.panel_no]
        visual_hint = _panel_frame_visual(session, page, panel)
        panel_briefs.append(
            PanelBrief(
                number=panel.panel_no,
                action=panel.action,
                characters=tuple(name_of(cid) for cid in contract["required_character_ids"]),
                forbidden=tuple(name_of(cid) for cid in contract["forbidden_character_ids"]),
                shot=visual_hint.get("shot", ""),
                location=visual_hint.get("location", ""),
                mood=visual_hint.get("mood", ""),
                props=tuple(visual_hint.get("props", ())),
            )
        )
    design = visual.design_spec_json or {}
    brief = PageBrief(
        layout=_page_layout(page),
        style=style_description(visual.style_preset, str(design.get("visual_style") or "")),
        direction=str(design.get("character_visual_direction") or ""),
        cast=_cast(references, names),
        continuity=_continuity_lines(continuity_state, name_of),
        panels=tuple(panel_briefs),
    )
    return render_page_prompt(brief), references


def _page_layout(page: FairyTaleComicPage) -> str:
    if page.layout_template == "landscape_quad_v2":
        return "quad"
    if page.layout_template == "landscape_single_v2":
        return "single"
    return "vertical"


def _prompt_names(references: list[dict]) -> dict[str, str]:
    return {
        str(item["character_id"]): prompt_name((item.get("design") or {}).get("name"), str(item["character_id"]))
        for item in references
        if isinstance(item, dict) and item.get("character_id")
    }


def _cast(references: list[dict], names: dict[str, str]) -> tuple[CastMember, ...]:
    cast: list[CastMember] = []
    for item in references:
        if not isinstance(item, dict) or not item.get("character_id"):
            continue
        design = item.get("design") or {}
        appearance = _appearance_from_spec(design)
        cast.append(
            CastMember(
                name=names[str(item["character_id"])],
                kind=str(design.get("kind") or appearance.kind),
                form=str(item.get("form") or ""),
                description=appearance.describe(),
            )
        )
    return tuple(cast)


def _continuity_lines(continuity_state: dict[str, dict[str, str]], name_of) -> tuple[str, ...]:
    lines = []
    for character_id, state in continuity_state.items():
        details = ", ".join(f"{key.replace('_', ' ')}: {str(value).replace('_', ' ')}" for key, value in state.items())
        if details:
            lines.append(f"{name_of(character_id)} — {details}")
    if continuity_state.get("emperor", {}).get("costume") == "underwear_only":
        lines.append("do not restore the default royal robe")
    return tuple(lines)


def _panel_frame_visual(session, page: FairyTaleComicPage, panel: FairyTaleComicPanel) -> dict:
    """Shot, setting, mood and props from the storyboard frame this panel was planned from.

    New panels carry them in ``state_snapshot_json['frame_visual']``; older panels are joined
    back to their frame through the verbatim-copied visual action.
    """
    snapshot = panel.state_snapshot_json if isinstance(panel.state_snapshot_json, dict) else {}
    stored = snapshot.get("frame_visual")
    if isinstance(stored, dict):
        return stored
    frame = session.scalars(
        select(StoryboardFrameRecord)
        .where(
            StoryboardFrameRecord.episode_id == page.episode_id,
            StoryboardFrameRecord.visual_action == panel.action,
        )
        .order_by(StoryboardFrameRecord.frame_no)
    ).first()
    return frame_visual_hint(frame) if frame is not None else {}


def _resolve_page_continuity_state(session, page: FairyTaleComicPage) -> dict[str, dict[str, str]]:
    """Resolve durable character state from structured snapshots and legacy story beats.

    Older confirmed plans recorded the clothing transition only in the action
    for the page where it happened. That transition is a known, source-backed
    state event, so it is carried forward for later pages instead of allowing
    the default turnaround wardrobe to reset it.
    """
    pages = session.scalars(
        select(FairyTaleComicPage)
        .where(
            FairyTaleComicPage.episode_id == page.episode_id,
            FairyTaleComicPage.page_no <= page.page_no,
        )
        .order_by(FairyTaleComicPage.page_no)
    ).all()
    state: dict[str, dict[str, str]] = {}
    for candidate in pages:
        panels = session.scalars(
            select(FairyTaleComicPanel)
            .where(
                FairyTaleComicPanel.comic_page_id == candidate.comic_page_id,
            )
            .order_by(FairyTaleComicPanel.panel_no)
        ).all()
        for panel in panels:
            snapshot = panel.state_snapshot_json if isinstance(panel.state_snapshot_json, dict) else {}
            explicit = snapshot.get("continuity_state")
            if isinstance(explicit, dict):
                for character_id, value in explicit.items():
                    if isinstance(value, dict):
                        state[str(character_id)] = {
                            str(key): str(item) for key, item in value.items() if item is not None
                        }
            if candidate.page_no >= page.page_no:
                continue
            action = str(panel.action or "").casefold()
            if "emperor" in action and "removes his real clothes" in action:
                state["emperor"] = {
                    "costume": "underwear_only",
                    "state": "real_clothes_removed",
                    "persists_until": "story_end",
                }
    return state


def _reference_asset_ids(references: list[dict]) -> list[str]:
    return [item["asset_id"] for item in references]


def _reference_set_hash(visual: FairyTaleVisualVersion, references: list[dict]) -> str:
    payload = {
        "layout_version": "reference_sheet_v1",
        "visual_version_id": visual.visual_version_id,
        "references": [
            {
                "character_id": item["character_id"],
                "asset_id": item["asset_id"],
                "form": item["form"],
            }
            for item in references
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _reference_sheet_asset(
    session,
    *,
    project_id: str,
    visual: FairyTaleVisualVersion,
    references: list[dict],
) -> tuple[str, str]:
    if not references:
        return "", ""
    reference_hash = _reference_set_hash(visual, references)
    for asset in session.query(PicturebookAsset).filter_by(project_id=project_id).all():
        metadata = asset.asset_metadata or {}
        if (
            metadata.get("renderer") == "fairy_tale_comic_media_v1"
            and metadata.get("asset_role") == "reference_sheet"
            and metadata.get("reference_set_hash") == reference_hash
        ):
            return asset.path, reference_hash
    stored = write_project_file(
        project_id,
        f"comic-v{visual.version_no}/reference-sets/{reference_hash}.png",
        _build_reference_sheet(references),
    )
    create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.MANIFEST,
        path=str(stored.path),
        mime_type="image/png",
        provider="reference_sheet_builder",
        metadata=comic_asset_metadata(
            adaptation_id=visual.adaptation_id,
            visual_version_id=visual.visual_version_id,
            asset_role="reference_sheet",
            reference_set_hash=reference_hash,
            provider_reference_asset_ids=_reference_asset_ids(references),
        ),
    )
    return str(stored.path), reference_hash


def _asset_has_current_reference_metadata(asset: PicturebookAsset, references: list[dict]) -> bool:
    metadata = asset.asset_metadata or {}
    return metadata.get("reference_mode") == "image_text_reference_sheet_v1" and list(
        metadata.get("reference_asset_ids") or []
    ) == _reference_asset_ids(references)


def _asset_has_current_canvas(asset: PicturebookAsset, page: FairyTaleComicPage) -> bool:
    """Do not reuse an asset whose metadata says landscape but whose file is not."""
    try:
        with Image.open(asset.path) as image:
            return image.size == _comic_page_target_size(page)
    except (OSError, ValueError):
        return False


def _legacy_page_image_asset(session, *, project_id: str, page: FairyTaleComicPage) -> PicturebookAsset | None:
    """Leave historical page pointers untouched instead of applying new preflight rules."""
    if not page.image_asset_id:
        return None
    asset = session.scalar(
        select(PicturebookAsset).where(
            PicturebookAsset.asset_id == page.image_asset_id,
            PicturebookAsset.project_id == project_id,
            PicturebookAsset.asset_type == AssetType.IMAGE.value,
        )
    )
    if asset is None:
        return None
    audit_status = (asset.asset_metadata or {}).get("audit_status")
    return asset if audit_status not in {"passed", "failed"} else None


def _validate_page_character_contract(session, page: FairyTaleComicPage) -> None:
    """Do not let a panel request a character set that its own contract rejects."""
    panels = session.scalars(
        select(FairyTaleComicPanel).where(
            FairyTaleComicPanel.comic_page_id == page.comic_page_id,
        )
    ).all()
    page_contract = resolve_page_character_contract(session, page)
    panel_contracts = {contract["panel_no"]: contract for contract in page_contract["panel_character_contracts"]}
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
    known_character_ids = {sheet.character_id for sheet in visual_sheets} | transient_ids
    for panel in panels:
        contract = panel_contracts.get(panel.panel_no)
        if contract is None:
            raise ComicImageContractError("character_contract_invalid")
        required = set(contract["required_character_ids"])
        forbidden = set(contract["forbidden_character_ids"])
        if required & forbidden:
            raise ComicImageContractError("character_contract_invalid")
        declared = set(
            canonical_character_ids(
                [{"character_id": character_id} for character_id in panel.character_ids_json or []],
                visual_sheets,
                include_unknown=True,
            )
        )
        if declared - known_character_ids:
            raise ComicImageContractError("character_contract_invalid")
        if declared and declared != required:
            raise ComicImageContractError("named_character_not_whitelisted")


def _build_reference_sheet(references: list[dict]) -> bytes:
    thumbs: list[tuple[str, Image.Image]] = []
    for item in references:
        path = item.get("path")
        if not path:
            continue
        with Image.open(path) as image:
            thumb = image.convert("RGB")
            thumb.thumbnail((420, 420), Image.Resampling.LANCZOS)
            thumbs.append((f"{item['character_id']} / {item['form']}", thumb.copy()))
    if not thumbs:
        raise ValueError("缺少可读取的角色参考设定图")

    columns = min(2, len(thumbs))
    cell_w = 480
    cell_h = 500
    rows = (len(thumbs) + columns - 1) // columns
    canvas = Image.new("RGB", (columns * cell_w, rows * cell_h), "#f8f3ea")
    draw = ImageDraw.Draw(canvas)
    for index, (label, image) in enumerate(thumbs):
        x = (index % columns) * cell_w
        y = (index // columns) * cell_h
        draw.text((x + 24, y + 18), label, fill="#111827")
        canvas.paste(image, (x + (cell_w - image.width) // 2, y + 64))
    output = BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()


def _call_provider(
    provider: ComicImageProvider,
    prompt: str,
    *,
    reference_image_path: str,
    reference_image_paths: list[str] | None = None,
    size: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> bytes:
    try:
        signature = inspect.signature(provider)
    except (TypeError, ValueError):
        return provider(prompt)
    parameters = signature.parameters
    accepts_kwargs = any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values())
    kwargs = {}
    if reference_image_path:
        if accepts_kwargs or "reference_image_paths" in parameters:
            kwargs["reference_image_path"] = reference_image_path
            kwargs["reference_image_paths"] = reference_image_paths
        elif "reference_image_path" in parameters:
            kwargs["reference_image_path"] = reference_image_path
    if size and (accepts_kwargs or "size" in parameters):
        kwargs["size"] = size
    if base_url and (accepts_kwargs or "base_url" in parameters):
        kwargs["base_url"] = base_url
    if model and (accepts_kwargs or "model" in parameters):
        kwargs["model"] = model
    return provider(prompt, **kwargs)


def _is_unsupported_image_tool_choice(exc: Exception) -> bool:
    message = str(exc)
    return "tool_choice" in message and "image_generation" in message and "not found" in message


def _is_content_policy_violation(exc: Exception) -> bool:
    message = str(exc).casefold()
    return "content_policy_violation" in message or "third-party content" in message


_POLICY_SAFE_PREAMBLE = (
    "Create a completely original fictional fairy-tale comic page. Every figure below is an original design: "
    "do not depict, imitate or resemble any existing famous character, franchise or trademark."
)


def _policy_safe_page_prompt(prompt: str) -> str:
    """Remove named identity inputs after a provider policy rejection.

    Plain-English prompts have their cast names replaced by neutral labels; prompts stored by
    older versions (JSON) go through the original JSON rewrite.
    """
    try:
        payload = json.loads(prompt)
    except (TypeError, ValueError):
        return _policy_safe_text_prompt(prompt)
    if not isinstance(payload, dict):
        return _policy_safe_text_prompt(str(prompt))
    return _policy_safe_json_prompt(payload)


def _policy_safe_text_prompt(prompt: str) -> str:
    names = cast_names(prompt)
    if not names:
        return _POLICY_SAFE_PREAMBLE + " No names, logos, captions or watermarks."
    labels = {name: f"Figure {chr(ord('A') + index)}" for index, name in enumerate(names[:26])}
    safe = prompt
    for name in sorted(labels, key=len, reverse=True):
        safe = re.sub(rf"(?<![\w]){re.escape(name)}(?![\w])", labels[name], safe)
    return _POLICY_SAFE_PREAMBLE + "\n" + safe


def _policy_safe_json_prompt(payload: dict) -> str:

    replacements: list[tuple[str, str]] = []
    labels: dict[str, str] = {}
    figure_index = 0
    object_index = 0

    def label_for(raw_id: object) -> str:
        nonlocal figure_index, object_index
        character_id = str(raw_id or "").strip()
        if not character_id:
            return "an unspecified original figure"
        if character_id in labels:
            return labels[character_id]
        if re.fullmatch(r"c\d+", character_id, flags=re.IGNORECASE):
            labels[character_id] = character_id
            return character_id
        lowered = character_id.casefold()
        if any(token in lowered for token in ("mother", "parent", "c2")):
            label = "the original parent"
        elif any(token in lowered for token in ("ring", "lamp", "object")):
            object_index += 1
            label = f"the original magical object {object_index}"
        else:
            figure_index += 1
            label = "the original young traveler" if figure_index == 1 else f"the original figure {figure_index}"
        labels[character_id] = label
        replacements.append((character_id, label))
        return label

    for reference in payload.get("character_reference_assets", []) or []:
        if not isinstance(reference, dict):
            continue
        reference_id = reference.get("character_id")
        label_for(reference_id)
        design = reference.get("design") or {}
        if isinstance(design, dict):
            name = str(design.get("name") or "").strip()
            if name:
                replacements.append((name, labels[str(reference_id).strip()]))

    source_panels = payload.get("panels", []) or []

    def safe_text(value: object) -> str:
        result = str(value or "")
        for raw, label in sorted(replacements, key=lambda pair: len(pair[0]), reverse=True):
            result = result.replace(raw, label)
        result = re.sub(r"(?i)his mother|her mother|the mother|mother", "the original parent", result)
        return result

    safe_panels: list[dict[str, object]] = []
    for panel in source_panels:
        if not isinstance(panel, dict):
            continue
        contract = panel.get("character_contract") or {}
        required = contract.get("required_character_ids", []) if isinstance(contract, dict) else []
        forbidden = contract.get("forbidden_character_ids", []) if isinstance(contract, dict) else []
        safe_panels.append(
            {
                "number": panel.get("number"),
                "action": safe_text(panel.get("action")),
                "required_characters": [label_for(item) for item in required if str(item).strip()],
                "forbidden_characters": [label_for(item) for item in forbidden if str(item).strip()],
            }
        )

    return json.dumps(
        {
            "format": payload.get("format", "landscape 16:9 comic page"),
            "style": "original European fairy-tale storybook comic",
            "panels": safe_panels,
            "requirements": [
                "Create completely original fictional characters with no resemblance to existing famous characters or franchises",
                "The attached approved reference sheet is the sole source of visual identity for every required character",
                "The reference sheet labels c1, c2, c3, c4, c5, and c6 are neutral internal slots; map panel rules to those labels exactly",
                "Match each required character's visual identity exactly, including face, hair, age, body proportions, clothing, colors, and props",
                "Use only the required_characters listed for each panel",
                "Never draw a forbidden_character in that panel",
                "Keep the four-panel reading order and the requested canvas",
                "No text, captions, logos, watermarks, or recognizable trademark designs",
            ],
        },
        ensure_ascii=False,
    )


def _text_reference_fallback_prompt(prompt: str) -> str:
    return (
        prompt
        + "\n\n"
        + "No reference image is attached to this request. Treat the cast descriptions above as strict identity "
        + "constraints: do not change any character's outfit, hair, body proportions, colours, props or form."
    )


def _unsupported_gateway_message(reference_error: Exception, text_error: Exception) -> str:
    return (
        "参考图模式和纯文生图模式均不可用：当前图片供应商网关不支持 gpt-image-2 图片协议。"
        "这不是某一页分镜或 prompt 的问题；最小图片请求也会被上游拒绝。"
        "请在“模型设置 -> 图片生成”切换到真实支持 /v1/images/generations 或 /v1/images/edits 的 Base URL/模型，"
        "或联系供应商修复 gpt-image-2 转发。"
        f"参考图模式错误：{reference_error}；纯文生图模式错误：{text_error}"
    )


def _comic_image_error_message(exc: Exception) -> str:
    message = str(exc)
    if _is_unsupported_image_tool_choice(exc):
        return (
            "图片模型接口不支持当前图片生成请求：上游返回 tool_choice=image_generation 不存在。"
            "请在“模型设置 -> 图片生成”检查 Base URL 是否为真实图片生成接口，"
            "并确认模型支持 /v1/images/generations。原始错误：" + message
        )
    return message


@dataclass(frozen=True)
class _ComicImageRun:
    project_id: str
    adaptation_id: str
    visual_version_id: str
    episode_id: str
    visual: Any
    total_pages: int

    def page_path(self, page: Any, name: str) -> str:
        return f"comic-v{self.visual.version_no}/episodes/{self.episode_id}/pages/{page.comic_page_id}/{name}"


@dataclass
class _PreparedComicPage:
    contract: Any
    provider_base_url: str
    provider_model: str
    prompt: str
    references: list[dict]
    reference_sheet_path: str
    reference_hash: str


@dataclass
class _ComicImageResponse:
    raw_image: bytes
    reference_mode: str
    reference_fallback_reason: str | None


@dataclass
class _ReferenceMode:
    """Which reference strategy produced the image on the current attempt."""

    mode: str = "image_text_reference_sheet_v1"
    fallback_reason: str | None = None


def generate_comic_page_images(
    session,
    *,
    project_id: str,
    adaptation_id: str,
    visual_version_id: str,
    episode_id: str,
    comic_page_ids: list[str] | None = None,
    regenerate: bool = False,
    provider: ComicImageProvider | None = None,
    progress: Callable[[str, str, str, dict | None], None] | None = None,
) -> dict:
    """Generate only selected confirmed comic pages; never reads legacy page assets."""
    if get_picturebook_project(session, project_id) is None:
        raise ValueError("绘本项目不存在")
    visual = session.scalar(
        select(FairyTaleVisualVersion).where(
            FairyTaleVisualVersion.visual_version_id == visual_version_id,
            FairyTaleVisualVersion.adaptation_id == adaptation_id,
            FairyTaleVisualVersion.status == "approved",
        )
    )
    if visual is None:
        raise ValueError("角色视觉版本未确认")
    wanted = set(comic_page_ids or [])
    pages = _select_comic_pages(session, episode_id=episode_id, visual_version_id=visual_version_id, wanted=wanted)
    result = {
        "generated": 0,
        "skipped": 0,
        "failed_pages": [],
        "failed_page_details": [],
        "asset_ids": [],
        "legacy_unverified_pages": [],
    }
    provider = provider or _default_image_provider_with_reference
    run = _ComicImageRun(project_id, adaptation_id, visual_version_id, episode_id, visual, len(pages))
    for page in pages:
        if wanted and page.comic_page_id not in wanted:
            continue
        if page.status != "confirmed":
            raise ValueError(f"漫画页 {page.page_no} 尚未确认")
        if not regenerate and _legacy_page_image_asset(session, project_id=project_id, page=page):
            result["skipped"] += 1
            result["legacy_unverified_pages"].append(page.comic_page_id)
            _report(
                progress,
                "info",
                f"第 {page.page_no}/{run.total_pages} 页已跳过：复用历史未审计图片",
                page,
                status="skipped",
            )
            continue
        try:
            asset = _generate_one_comic_page(
                session, run, page, regenerate=regenerate, provider=provider, progress=progress
            )
            if asset is None:
                result["skipped"] += 1
                continue
            page.image_asset_id = asset.asset_id
            result["generated"] += 1
            result["asset_ids"].append(asset.asset_id)
            # Release the asset write lock before starting the next page.
            session.commit()
            _report(
                progress, "info", f"第 {page.page_no}/{run.total_pages} 页漫画图片生成完成", page, status="generated"
            )
        except Exception as exc:
            _record_comic_page_failure(run, page, exc, result, progress)
    session.flush()
    return result


def _select_comic_pages(session, *, episode_id: str, visual_version_id: str, wanted: set[str]) -> list:
    if not wanted:
        return list_canonical_comic_pages(session, episode_id=episode_id, visual_version_id=visual_version_id)
    return session.scalars(
        select(FairyTaleComicPage)
        .where(
            FairyTaleComicPage.episode_id == episode_id,
            FairyTaleComicPage.visual_version_id == visual_version_id,
            FairyTaleComicPage.comic_page_id.in_(wanted),
        )
        .order_by(FairyTaleComicPage.page_no)
    ).all()


def _report(progress, level: str, message: str, page, **details) -> None:
    if progress:
        progress(
            "planning_segments",
            level,
            message,
            {"page_no": page.page_no, "page_id": page.comic_page_id, **details},
        )


def _generate_one_comic_page(session, run: _ComicImageRun, page, *, regenerate: bool, provider, progress):
    """Generate, audit and store one page image. Returns the new asset, or ``None`` when an up-to-date one exists."""
    _validate_page_character_contract(session, page)
    prepared = _prepare_comic_page_prompt(session, run, page)
    existing = latest_comic_asset(
        session,
        project_id=run.project_id,
        asset_type=AssetType.IMAGE.value,
        adaptation_id=run.adaptation_id,
        visual_version_id=run.visual_version_id,
        comic_page_id=page.comic_page_id,
    )
    if (
        existing
        and not regenerate
        and _asset_has_current_reference_metadata(existing, prepared.references)
        and _asset_has_current_canvas(existing, page)
    ):
        return None
    # Persist prompt/page metadata before waiting on the external image
    # provider. Holding SQLite's write transaction across a slow provider
    # call blocks unrelated writes, including model-settings updates.
    session.commit()
    response = _request_comic_page_image(provider, prepared, run, page, progress)
    return _store_comic_page_image(session, run, page, prepared, response)


def _prepare_comic_page_prompt(session, run: _ComicImageRun, page) -> _PreparedComicPage:
    """Resolve the canvas contract and references, and persist the prompt as a manifest asset."""
    from taletoon.model_settings.service import resolve_provider_runtime_config

    image_settings = resolve_provider_runtime_config("image")  # canvas from IMAGE_CANVAS_SIZE
    contract = resolve_comic_canvas_contract(page, image_settings)
    prompt, references = _prompt(session, page, run.visual, project_id=run.project_id)
    page.reference_asset_ids_json = _reference_asset_ids(references)
    reference_sheet_path, reference_hash = _reference_sheet_asset(
        session,
        project_id=run.project_id,
        visual=run.visual,
        references=references,
    )
    if contract:
        page.visual_audit_json = {
            "status": "pending",
            "code": "",
            "canvas_contract": {
                "requested_size": contract.requested_size,
                "expected_aspect_ratio": contract.expected_aspect_ratio,
                "render_size": list(contract.render_size),
                "fit_strategy": contract.fit_strategy,
                "mismatch_policy": contract.mismatch_policy,
                "provider_profile_id": contract.provider_profile_id,
            },
            "reference_set_hash": reference_hash,
        }
    prompt_path = write_project_file(
        run.project_id,
        run.page_path(page, "prompt.json"),
        json.dumps({"prompt": prompt}, ensure_ascii=False).encode("utf-8"),
    )
    prompt_asset = create_picturebook_asset(
        session,
        project_id=run.project_id,
        asset_type=AssetType.MANIFEST,
        path=str(prompt_path.path),
        mime_type="application/json",
        provider="prompt_builder",
        prompt=prompt,
        metadata={
            "adaptation_id": run.adaptation_id,
            "visual_version_id": run.visual_version_id,
            "comic_page_id": page.comic_page_id,
            "episode_id": run.episode_id,
            "asset_role": "image_prompt",
        },
    )
    page.prompt_asset_id = prompt_asset.asset_id
    return _PreparedComicPage(
        contract=contract,
        provider_base_url=str(getattr(image_settings, "base_url", "") or ""),
        provider_model=str(getattr(image_settings, "model_name", "") or ""),
        prompt=prompt,
        references=references,
        reference_sheet_path=reference_sheet_path,
        reference_hash=reference_hash,
    )


def _request_comic_page_image(provider, prepared: _PreparedComicPage, run: _ComicImageRun, page, progress):
    """Call the image provider with bounded retries on transient errors."""
    last_error: Exception | None = None
    raw_image = None
    reference = _ReferenceMode()
    for attempt in range(1, PICTUREBOOK_IMAGE_MAX_ATTEMPTS + 1):
        # Each attempt starts from the reference-sheet request, so its mode must too.
        reference = _ReferenceMode()
        _report(
            progress,
            "info",
            (
                f"正在生成第 {page.page_no}/{run.total_pages} 页漫画图片，"
                f"第 {attempt}/{PICTUREBOOK_IMAGE_MAX_ATTEMPTS} 次尝试，单张超时 600s"
            ),
            page,
            attempt=attempt,
            max_attempts=PICTUREBOOK_IMAGE_MAX_ATTEMPTS,
            status="generating",
        )
        try:
            raw_image = _call_provider_with_fallbacks(provider, prepared, reference)
            break
        except Exception as exc:
            last_error = exc
            if attempt < PICTUREBOOK_IMAGE_MAX_ATTEMPTS and _is_retryable_image_error(exc):
                continue
            raise ComicImageProviderError(_redact_provider_error(exc)) from exc
    if raw_image is None:
        raise ComicImageProviderError(_redact_provider_error(last_error or RuntimeError("图片生成返回空结果")))
    return _ComicImageResponse(raw_image, reference.mode, reference.fallback_reason)


def _call_provider_with_fallbacks(provider, prepared: _PreparedComicPage, reference: _ReferenceMode):
    """Reference-sheet request first; degrade to a policy-safe or text-only prompt when the provider demands it."""
    size = prepared.contract.requested_size if prepared.contract else None
    common = {"size": size, "base_url": prepared.provider_base_url, "model": prepared.provider_model}
    reference_image_paths = [str(item["path"]) for item in prepared.references if item.get("path")]
    try:
        return _call_provider(
            provider,
            prepared.prompt,
            reference_image_path=prepared.reference_sheet_path,
            reference_image_paths=reference_image_paths,
            **common,
        )
    except Exception as exc:
        if _is_content_policy_violation(exc):
            reference.mode = "policy_safe_text_v1"
            reference.fallback_reason = str(exc)
            return _call_provider(
                provider,
                _policy_safe_page_prompt(prepared.prompt),
                reference_image_path="",
                reference_image_paths=[],
                **common,
            )
        if not _is_unsupported_image_tool_choice(exc):
            raise
        reference.mode = "textual_reference_fallback_v1"
        reference.fallback_reason = str(exc)
        try:
            return _call_provider(
                provider,
                _text_reference_fallback_prompt(prepared.prompt),
                reference_image_path="",
                **common,
            )
        except Exception as fallback_exc:
            if _is_unsupported_image_tool_choice(fallback_exc):
                raise RuntimeError(_unsupported_gateway_message(exc, fallback_exc)) from fallback_exc
            raise


def _image_metadata(run: _ComicImageRun, page, prepared: _PreparedComicPage, response: _ComicImageResponse, **fields):
    return comic_image_audit_metadata(
        adaptation_id=run.adaptation_id,
        visual_version_id=run.visual_version_id,
        comic_page_id=page.comic_page_id,
        episode_id=run.episode_id,
        provider_reference_asset_ids=_reference_asset_ids(prepared.references),
        reference_set_hash=prepared.reference_hash,
        prompt_asset_id=page.prompt_asset_id,
        reference_mode=response.reference_mode,
        reference_asset_ids=_reference_asset_ids(prepared.references),
        reference_sheet_path=prepared.reference_sheet_path,
        **fields,
    )


def _store_audited_raw_image(session, run, page, prepared, response, attempt_id: str) -> dict:
    """Persist the provider's raw image with its canvas audit; raise if the audit failed."""
    contract = prepared.contract
    audit = audit_raw_comic_image(response.raw_image, contract)
    try:
        raw_stored = write_project_file(
            run.project_id, run.page_path(page, f"raw/{attempt_id}.png"), response.raw_image
        )
    except (OSError, ValueError) as exc:
        raise ComicImageContractError("image_raw_asset_write_failed") from exc
    raw_metadata = _image_metadata(
        run,
        page,
        prepared,
        response,
        asset_role=AssetType.RAW_IMAGE.value,
        requested_size=contract.requested_size,
        actual_size=audit["actual_size"],
        render_size=list(contract.render_size),
        expected_aspect_ratio=contract.expected_aspect_ratio,
        fit_strategy=contract.fit_strategy,
        audit_status=audit["audit_status"],
        audit_code=audit["audit_code"],
        provider_profile_id=contract.provider_profile_id,
    )
    raw_metadata["aspect_ratio_error"] = audit.get("aspect_ratio_error", 0)
    raw_metadata["aspect_ratio_normalized"] = audit.get("aspect_ratio_normalized", False)
    if response.reference_fallback_reason:
        raw_metadata["reference_fallback_reason"] = _redact_provider_error(
            RuntimeError(response.reference_fallback_reason)
        )
    create_picturebook_asset(
        session,
        project_id=run.project_id,
        asset_type=AssetType.RAW_IMAGE,
        path=str(raw_stored.path),
        mime_type="image/png",
        provider="image_provider",
        prompt=prepared.prompt,
        metadata=raw_metadata,
    )
    page.visual_audit_json = {
        **(page.visual_audit_json or {}),
        "status": audit["audit_status"],
        "code": audit["audit_code"],
        "actual_size": audit["actual_size"],
        "aspect_ratio_error": audit.get("aspect_ratio_error", 0),
        "aspect_ratio_normalized": audit.get("aspect_ratio_normalized", False),
    }
    if audit["audit_status"] != "passed":
        raise ComicImageContractError(str(audit["audit_code"]))
    return audit


def _store_comic_page_image(session, run: _ComicImageRun, page, prepared: _PreparedComicPage, response):
    contract = prepared.contract
    target_size = _comic_page_target_size(page)
    audit: dict = {}
    if contract:
        attempt_id = uuid4().hex
        audit = _store_audited_raw_image(session, run, page, prepared, response, attempt_id)
        image = resize_comic_image_without_crop(response.raw_image, contract)
        stored = write_project_file(run.project_id, run.page_path(page, f"rendered/{attempt_id}.png"), image)
    else:
        image = normalize_picturebook_frame(response.raw_image, target_size=target_size)
        stored = write_project_file(run.project_id, run.page_path(page, "image.png"), image)
    metadata = _image_metadata(
        run,
        page,
        prepared,
        response,
        asset_role=AssetType.IMAGE.value,
        requested_size=contract.requested_size if contract else "",
        actual_size=audit["actual_size"] if contract else list(target_size),
        render_size=list(target_size),
        expected_aspect_ratio=contract.expected_aspect_ratio if contract else "",
        fit_strategy=contract.fit_strategy if contract else "legacy_normalize",
        audit_status="passed",
        provider_profile_id=contract.provider_profile_id if contract else "",
        quality_status="pending",
    )
    metadata["layout_template"] = page.layout_template
    metadata["canvas_aspect_ratio"] = "16:9" if target_size == _COMIC_LANDSCAPE_SIZE else "9:16"
    metadata["panel_aspect_ratio"] = page.panel_aspect_ratio or metadata["canvas_aspect_ratio"]
    metadata["image_width"] = target_size[0]
    metadata["image_height"] = target_size[1]
    metadata["prompt_asset_id"] = page.prompt_asset_id
    if contract:
        metadata["aspect_ratio_error"] = audit.get("aspect_ratio_error", 0)
        metadata["aspect_ratio_normalized"] = audit.get("aspect_ratio_normalized", False)
    if response.reference_fallback_reason:
        metadata["reference_fallback_reason"] = _redact_provider_error(RuntimeError(response.reference_fallback_reason))
    return create_picturebook_asset(
        session,
        project_id=run.project_id,
        asset_type=AssetType.IMAGE,
        path=str(stored.path),
        mime_type="image/png",
        provider="image_provider",
        prompt=prepared.prompt,
        metadata=metadata,
    )


def _record_comic_page_failure(run: _ComicImageRun, page, exc: Exception, result: dict, progress) -> None:
    code = getattr(
        exc,
        "code",
        "image_provider_error" if isinstance(exc, ComicImageProviderError) else "image_generation_failed",
    )
    if isinstance(exc, ComicImageProviderError):
        page.visual_audit_json = {
            **(page.visual_audit_json or {}),
            "status": "failed",
            "code": code,
            "provider_error": _redact_provider_error(exc),
        }
    elif isinstance(exc, ComicImageContractError):
        page.visual_audit_json = {**(page.visual_audit_json or {}), "status": "failed", "code": code}
    result["failed_pages"].append(page.page_no)
    result["failed_page_details"].append(
        {
            "comic_page_id": page.comic_page_id,
            "page_no": page.page_no,
            "code": code,
            "error": _comic_image_error_message(exc),
        }
    )
    _report(
        progress,
        "error",
        f"第 {page.page_no}/{run.total_pages} 页漫画图片失败：{_comic_image_error_message(exc)}",
        page,
        status="failed",
        code=code,
    )
