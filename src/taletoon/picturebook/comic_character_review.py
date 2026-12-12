"""Fail-closed multimodal identity review for generated fairy-tale comic pages."""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageFont

from taletoon.config import Settings
from taletoon.multimodal.adapters import MimoMultimodalClient
from taletoon.multimodal.schemas import MultimodalContentInput


class CharacterReviewError(RuntimeError):
    """A character page cannot be verified for production."""

    retryable = True


class CharacterReviewRejected(CharacterReviewError):
    """The reviewer looked at the page and judged a character wrong (not a provider failure).

    Not retried by the node runner: the page step already redrew once with the
    reviewer's feedback, and more automatic redraws would only add image costs.
    The person decides whether to continue.
    """

    retryable = False

    def __init__(self, failed_panels: list[Any]) -> None:
        self.failed_panels = failed_panels
        super().__init__("角色图片审核未通过：" + json.dumps(failed_panels, ensure_ascii=False))

    def correction_note(self) -> str:
        """The reviewer's reasons, phrased as an instruction for the next drawing."""
        notes = []
        for item in self.failed_panels:
            if isinstance(item, dict):
                reason = str(item.get("reason") or "").strip()
                panel = item.get("panel_no")
                if reason:
                    notes.append(f"Panel {panel}: {reason}")
        return " ".join(notes)


class CharacterReviewer(Protocol):
    def analyze_content(self, inputs: MultimodalContentInput) -> Any: ...


REVIEW_SHEET_WIDTH = 1024
REVIEW_PROMPT_PREFIX = "FAIRY_TALE_PANEL_REVIEW_V2:"


def _data_uri(payload: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(payload).decode("ascii")


def _jpeg(canvas: Image.Image) -> bytes:
    output = BytesIO()
    canvas.save(output, format="JPEG", quality=88)
    return output.getvalue()


def _review_sheet(image_path: str, references: list[dict[str, Any]]) -> bytes:
    """Whole page plus every reference, stacked (used only for layouts without known panel boxes)."""
    images = [Image.open(image_path).convert("RGB")]
    images.extend(Image.open(str(item["path"])).convert("RGB") for item in references)
    for image in images:
        image.thumbnail((REVIEW_SHEET_WIDTH, 720), Image.Resampling.LANCZOS)
    width = max(image.width for image in images)
    canvas = Image.new("RGB", (width, sum(image.height for image in images)), "white")
    offset = 0
    for image in images:
        canvas.paste(image, (0, offset))
        offset += image.height
    return _jpeg(canvas)


def panel_boxes(size: tuple[int, int], layout: str | None, panel_count: int) -> list[tuple[int, int, int, int]] | None:
    """Pixel boxes of the panels, in panel order, for layouts whose geometry is fixed."""
    width, height = size
    if layout == "landscape_quad_v2" and panel_count == 4:
        half_w, half_h = width // 2, height // 2
        return [
            (0, 0, half_w, half_h),
            (half_w, 0, width, half_h),
            (0, half_h, half_w, height),
            (half_w, half_h, width, height),
        ]
    if layout == "landscape_single_v2" and panel_count == 1:
        return [(0, 0, width, height)]
    return None


def _label_font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def _panel_sheet(panel: Image.Image, references: list[dict[str, Any]]) -> bytes:
    """One panel at full resolution, then each of its characters' sheets with the character id written on it.

    Labels let the reviewer tell sheets apart instead of guessing by order;
    the panel keeps enough pixels to judge a veil, a hat or a pattern.
    """
    panel = panel.copy()
    panel.thumbnail((REVIEW_SHEET_WIDTH, REVIEW_SHEET_WIDTH), Image.Resampling.LANCZOS)
    tiles = []
    font = _label_font(28)
    for item in references:
        sheet = Image.open(str(item["path"])).convert("RGB")
        sheet.thumbnail((REVIEW_SHEET_WIDTH, 460), Image.Resampling.LANCZOS)
        tile = Image.new("RGB", (sheet.width, sheet.height + 44), "white")
        tile.paste(sheet, (0, 44))
        ImageDraw.Draw(tile).text(
            (10, 6),
            f"REFERENCE: {item['character_id']} ({item.get('label') or item['character_id']})",
            fill="black",
            font=font,
        )
        tiles.append(tile)
    width = max([panel.width, *(tile.width for tile in tiles)])
    divider = 12
    canvas = Image.new("RGB", (width, panel.height + sum(tile.height + divider for tile in tiles)), (200, 200, 200))
    canvas.paste(panel, (0, 0))
    offset = panel.height
    for tile in tiles:
        offset += divider
        canvas.paste(tile, (0, offset))
        offset += tile.height
    return _jpeg(canvas)


def _traits(reference: dict[str, Any]) -> str:
    from taletoon.picturebook.character_design_prompts import _appearance_from_spec

    try:
        return _appearance_from_spec(dict(reference.get("design") or {})).describe()
    except Exception:  # noqa: BLE001 - descriptions only help; a bad spec must not block review
        return ""


def _label(reference: dict[str, Any]) -> str:
    from taletoon.picturebook.character_design_prompts import prompt_name

    return prompt_name((reference.get("design") or {}).get("name"), str(reference["character_id"]))


def _reviewer_from_settings(reviewer: CharacterReviewer | None) -> CharacterReviewer:
    if reviewer is not None:
        return reviewer
    settings = Settings()
    if not (settings.multimodal_enabled and settings.multimodal_base_url and settings.multimodal_api_key):
        raise CharacterReviewError("角色图片审核不可用：请配置并启用多模态模型")
    return MimoMultimodalClient(
        base_url=settings.multimodal_base_url,
        api_key=settings.multimodal_api_key,
        model=settings.multimodal_model,
    )


def _judge_panel(contract: dict[str, Any], review: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """(panel evidence, minor differences). Evidence has ``passed`` and the legacy fields."""
    panel_no = int(contract["panel_no"])
    required = set(contract.get("required_character_ids") or [])
    referenced = set(contract.get("reference_character_ids", contract.get("required_character_ids") or []))
    transient = required - referenced
    if isinstance(review.get("characters"), list):  # V2: per character, identity issues vs minor differences
        by_id = {str(item.get("character_id")): item for item in review["characters"] if isinstance(item, dict)}
        missing = sorted(cid for cid in referenced & required if not (by_id.get(cid) or {}).get("present", False))
        identity = [
            f"{cid}: {issue}"
            for cid, item in by_id.items()
            if cid in referenced
            for issue in (item.get("identity_issues") or [])
            if str(issue).strip()
        ]
        minor = [
            f"{cid}: {diff}"
            for cid, item in by_id.items()
            for diff in (item.get("minor_differences") or [])
            if str(diff).strip()
        ]
        wrong = [str(cid) for cid in (review.get("wrong_character_ids") or [])]
        passed = not missing and not identity and not wrong
        evidence = {
            "panel_no": panel_no,
            "required_character_ids": sorted(required),
            "missing_character_ids": missing,
            "wrong_character_ids": wrong,
            "identity_match": not identity,
            "reference_adherence": not identity,
            "reason": "；".join(identity + [f"缺少 {cid}" for cid in missing] + [f"不应出现 {cid}" for cid in wrong]),
            "minor_differences": minor,
            "passed": passed,
        }
        return evidence, minor
    # V1: one verdict per panel
    item = next(
        (
            entry
            for entry in review.get("panels") or []
            if isinstance(entry, dict) and int(entry.get("panel_no", 0)) == panel_no
        ),
        None,
    )
    if item is None:
        raise CharacterReviewError("角色图片审核缺少面板结果")
    no_role_error = not item.get("missing_character_ids") and not item.get("wrong_character_ids")
    reference_ok = item.get("reference_adherence") is True or (bool(transient) and no_role_error)
    identity_ok = item.get("identity_match") is True or (bool(transient) and no_role_error)
    return {**item, "passed": bool(identity_ok and reference_ok and no_role_error)}, []


def verify_page_character_identity(
    *,
    image_path: str,
    panel_contracts: list[dict[str, Any]],
    references: list[dict[str, Any]],
    reviewer: CharacterReviewer | None = None,
    layout: str | None = None,
) -> dict[str, Any]:
    """Review every panel against its characters' sheets; raise ``CharacterReviewRejected`` on identity errors.

    Each panel is reviewed on its own crop at full resolution with only its
    characters' labelled sheets. Only identity errors fail a panel (a different
    face, hair, skin, age, build, main outfit colour or garment, a missing
    signature item, a wrong or missing character). Differences that come from
    pose, angle, motion, folds, drape, lighting or partial view are recorded as
    minor and do not fail the page.
    """
    reviewer = _reviewer_from_settings(reviewer)
    contracts = sorted(panel_contracts, key=lambda item: int(item["panel_no"]))
    page = Image.open(image_path).convert("RGB")
    boxes = panel_boxes(page.size, layout, len(contracts))
    by_id = {str(item["character_id"]): {**item, "label": _label(item)} for item in references}
    evidence, warnings = [], []
    if boxes is None:
        # Unknown geometry: one review of the whole page, as before.
        description = "FAIRY_TALE_CHARACTER_REVIEW_V1:\n" + json.dumps(
            {
                "panels": contracts,
                "references": [{"character_id": item["character_id"], "form": item["form"]} for item in references],
            },
            ensure_ascii=False,
        )
        result = reviewer.analyze_content(
            MultimodalContentInput(
                platform="fairy_tale_comic",
                creator_id="production",
                content_id=Path(image_path).stem,
                title="角色一致性审核",
                description=description,
                cover_url=_data_uri(_review_sheet(image_path, references)),
                modalities=["image"],
            )
        )
        review = dict(getattr(result, "creative_patterns", {}) or {}).get("character_review")
        if not isinstance(review, dict) or not isinstance(review.get("panels"), list):
            raise CharacterReviewError("角色图片审核返回格式无效")
        for contract in contracts:
            panel, minor = _judge_panel(contract, review)
            evidence.append(panel)
            warnings.extend(minor)
    else:
        for contract, box in zip(contracts, boxes, strict=True):
            needed = [
                cid
                for cid in contract.get("reference_character_ids", contract.get("required_character_ids") or [])
                if cid in by_id
            ]
            panel_refs = [by_id[cid] for cid in needed]
            description = (
                REVIEW_PROMPT_PREFIX
                + "\n"
                + json.dumps(
                    {
                        "panel_no": int(contract["panel_no"]),
                        "required_characters": [
                            {"character_id": cid, "name": by_id[cid]["label"], "signature_traits": _traits(by_id[cid])}
                            for cid in needed
                        ],
                        "required_without_reference": sorted(
                            set(contract.get("required_character_ids") or []) - set(needed)
                        ),
                        "forbidden_character_ids": list(contract.get("forbidden_character_ids") or []),
                    },
                    ensure_ascii=False,
                )
            )
            result = reviewer.analyze_content(
                MultimodalContentInput(
                    platform="fairy_tale_comic",
                    creator_id="production",
                    content_id=f"{Path(image_path).stem}-panel-{contract['panel_no']}",
                    title="角色一致性审核",
                    description=description,
                    cover_url=_data_uri(_panel_sheet(page.crop(box), panel_refs)),
                    modalities=["image"],
                )
            )
            review = dict(getattr(result, "creative_patterns", {}) or {}).get("character_review")
            if not isinstance(review, dict):
                raise CharacterReviewError("角色图片审核返回格式无效")
            panel, minor = _judge_panel(contract, review)
            evidence.append(panel)
            warnings.extend(f"第 {contract['panel_no']} 格 {item}" for item in minor)
    failed = [item for item in evidence if not item.get("passed")]
    if failed:
        raise CharacterReviewRejected(
            [{key: value for key, value in item.items() if key != "passed"} for item in failed]
        )
    return {"status": "passed", "panels": evidence, "warnings": warnings}
