"""Fail-closed multimodal identity review for generated fairy-tale comic pages."""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
from typing import Any, Protocol

from PIL import Image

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


def _data_uri(payload: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(payload).decode("ascii")


def _review_sheet(image_path: str, references: list[dict[str, Any]]) -> bytes:
    """Place the page and all reference sheets in one model-visible image.

    Kept small on purpose: the sheet travels base64-encoded inside the JSON
    request, and full-resolution PNGs (10+ MB) get connections dropped by
    gateways. 1024 px wide JPEG is plenty to judge character identity.
    """
    images = [Image.open(image_path).convert("RGB")]
    images.extend(Image.open(str(item["path"])).convert("RGB") for item in references)
    resized = []
    for image in images:
        image.thumbnail((REVIEW_SHEET_WIDTH, 720), Image.Resampling.LANCZOS)
        resized.append(image)
    width = max(image.width for image in resized)
    canvas = Image.new("RGB", (width, sum(image.height for image in resized)), "white")
    offset = 0
    for image in resized:
        canvas.paste(image, (0, offset))
        offset += image.height
    output = BytesIO()
    canvas.save(output, format="JPEG", quality=85)
    return output.getvalue()


def verify_page_character_identity(
    *,
    image_path: str,
    panel_contracts: list[dict[str, Any]],
    references: list[dict[str, Any]],
    reviewer: CharacterReviewer | None = None,
) -> dict[str, Any]:
    """Return persisted per-panel review evidence or raise on any uncertainty."""
    settings = Settings()
    if reviewer is None:
        if not (settings.multimodal_enabled and settings.multimodal_base_url and settings.multimodal_api_key):
            raise CharacterReviewError("角色图片审核不可用：请配置并启用多模态模型")
        reviewer = MimoMultimodalClient(
            base_url=settings.multimodal_base_url,
            api_key=settings.multimodal_api_key,
            model=settings.multimodal_model,
        )
    description = "FAIRY_TALE_CHARACTER_REVIEW_V1:\n" + json.dumps(
        {
            "panels": panel_contracts,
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
    expected = {int(item["panel_no"]) for item in panel_contracts}
    actual = {int(item.get("panel_no", 0)) for item in review["panels"] if isinstance(item, dict)}
    if expected != actual:
        raise CharacterReviewError("角色图片审核缺少面板结果")
    contracts_by_panel = {int(item["panel_no"]): item for item in panel_contracts}
    failed = []
    for item in review["panels"]:
        if not isinstance(item, dict):
            failed.append(item)
            continue
        contract = contracts_by_panel.get(int(item.get("panel_no", 0)), {})
        required = set(contract.get("required_character_ids") or [])
        referenced = set(contract.get("reference_character_ids", contract.get("required_character_ids") or []))
        transient = required - referenced
        no_reported_role_error = not item.get("missing_character_ids") and not item.get("wrong_character_ids")
        reference_ok = item.get("reference_adherence") is True or (transient and no_reported_role_error)
        identity_ok = item.get("identity_match") is True or (transient and no_reported_role_error)
        if not (identity_ok and reference_ok and no_reported_role_error):
            failed.append(item)
    if review.get("passed") is not True or failed:
        raise CharacterReviewRejected(failed or review["panels"])
    return {"status": "passed", "panels": review["panels"]}
