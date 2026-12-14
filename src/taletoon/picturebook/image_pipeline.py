from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from io import BytesIO
from pathlib import Path
import socket
import urllib.error

from PIL import Image, ImageOps
from sqlalchemy import select

from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleVisualVersion,
    PicturebookAsset,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.image_generation.client import ImageGenerationError, generate_image_bytes
from taletoon.image_generation.schemas import (
    DEFAULT_SIZE,
    ImageGenerationInput,
    ImageGenerationMode,
)
from taletoon.model_settings.schemas import ImageCanvasProfile
from taletoon.model_settings.service import get_model_settings
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata, comic_image_audit_metadata
from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
from taletoon.picturebook.production_models import ProductionConfigSnapshot, normalize_delivery_config
from taletoon.picturebook.production_repositories import find_reusable_asset, get_delivery_variant
from taletoon.picturebook.repositories import (
    create_picturebook_asset,
    get_picturebook_project,
)
from taletoon.picturebook.schemas import AssetType
from taletoon.picturebook.storage import get_project_dir, write_project_file

ImageProvider = Callable[[str], bytes]
PICTUREBOOK_IMAGE_TIMEOUT_SECONDS = 600
PICTUREBOOK_IMAGE_MAX_ATTEMPTS = 2
_STORY_IMAGE_SIZE = (1080, 1920)
COMIC_ASPECT_RATIO_TOLERANCE = 0.005


class ComicImageContractError(ValueError):
    """A deterministic canvas/audit failure that must not trigger a retry."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class ComicImageCanvasContract:
    requested_size: str
    expected_aspect_ratio: str
    render_size: tuple[int, int]
    fit_strategy: str
    mismatch_policy: str
    provider_profile_id: str


def _canvas_profile(image_settings) -> ImageCanvasProfile | None:
    if isinstance(image_settings, ImageCanvasProfile):
        return image_settings
    profile = getattr(image_settings, "image_canvas_profile", None)
    if profile is None:
        strategy = getattr(image_settings, "strategy_json", None)
        if isinstance(strategy, dict):
            profile = strategy.get("image_canvas_profile")
    if profile is None:
        from taletoon.model_settings.service import image_canvas_profile_from_env

        return image_canvas_profile_from_env()
    if isinstance(profile, ImageCanvasProfile):
        return profile
    try:
        return ImageCanvasProfile.model_validate(profile)
    except (TypeError, ValueError) as exc:
        raise ComicImageContractError("image_canvas_profile_missing") from exc


def _parse_exact_landscape_size(size: str) -> tuple[int, int]:
    try:
        width_text, height_text = size.split("x", maxsplit=1)
        width, height = int(width_text), int(height_text)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ComicImageContractError("image_canvas_profile_missing") from exc
    if width <= 0 or height <= 0 or width * 9 != height * 16:
        raise ComicImageContractError("image_canvas_profile_missing")
    return width, height


# One automatic redraw when the character review rejects a page.
PAGE_REVIEW_REDRAWS = 1


def resolve_comic_canvas_contract(page, image_settings) -> ComicImageCanvasContract | None:
    """Resolve the provider-declared exact canvas for new landscape comic pages."""
    if getattr(page, "layout_template", "") not in {"landscape_quad_v2", "landscape_single_v2"}:
        return None
    profile = _canvas_profile(image_settings)
    if profile is None:
        raise ComicImageContractError("image_canvas_profile_missing")
    selected_size = profile.comic_landscape_size
    if not selected_size or selected_size not in profile.supported_sizes:
        raise ComicImageContractError("image_canvas_profile_missing")
    _parse_exact_landscape_size(selected_size)
    return ComicImageCanvasContract(
        requested_size=selected_size,
        expected_aspect_ratio="16:9",
        render_size=(1920, 1080),
        fit_strategy="resize_only_no_crop",
        mismatch_policy="block_page",
        provider_profile_id=profile.profile_id,
    )


def audit_raw_comic_image(
    image_bytes: bytes,
    contract: ComicImageCanvasContract,
) -> dict[str, object]:
    """Read source dimensions before rendering so a Provider mismatch stays visible."""
    try:
        with Image.open(BytesIO(image_bytes)) as image:
            actual_size = [image.width, image.height]
    except (OSError, ValueError) as exc:
        return {
            "actual_size": [],
            "audit_status": "failed",
            "audit_code": "image_decode_failed",
            "error": str(exc),
        }
    width, height = actual_size
    if width <= 0 or height <= 0:
        return {
            "actual_size": actual_size,
            "audit_status": "failed",
            "audit_code": "image_aspect_ratio_mismatch",
        }
    expected_ratio = 16 / 9
    actual_ratio = width / height
    ratio_error = abs(actual_ratio - expected_ratio) / expected_ratio
    if ratio_error > COMIC_ASPECT_RATIO_TOLERANCE:
        return {
            "actual_size": actual_size,
            "audit_status": "failed",
            "audit_code": "image_aspect_ratio_mismatch",
            "aspect_ratio_error": ratio_error,
            "aspect_ratio_normalized": False,
        }
    return {
        "actual_size": actual_size,
        "audit_status": "passed",
        "audit_code": "",
        "aspect_ratio_error": ratio_error,
        "aspect_ratio_normalized": ratio_error > 0,
    }


def resize_comic_image_without_crop(
    image_bytes: bytes,
    contract: ComicImageCanvasContract,
) -> bytes:
    """Scale an already-audited source to delivery size without crop or padding."""
    audit = audit_raw_comic_image(image_bytes, contract)
    if audit["audit_status"] != "passed":
        raise ComicImageContractError(str(audit["audit_code"]))
    with Image.open(BytesIO(image_bytes)) as image:
        rendered = image.convert("RGB").resize(contract.render_size, Image.Resampling.LANCZOS)
        output = BytesIO()
        rendered.save(output, format="PNG")
    return output.getvalue()


def normalize_picturebook_frame(
    image_bytes: bytes,
    target_size: tuple[int, int] = _STORY_IMAGE_SIZE,
) -> bytes:
    with Image.open(BytesIO(image_bytes)) as image:
        rendered = ImageOps.fit(
            image.convert("RGB"),
            target_size,
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        output = BytesIO()
        rendered.save(output, format="PNG")
    return output.getvalue()


_normalize_story_canvas = normalize_picturebook_frame


def _default_image_provider(prompt: str) -> bytes:
    return _default_image_provider_with_reference(prompt, reference_image_path=None)


def _default_image_provider_with_reference(
    prompt: str,
    *,
    reference_image_path: str | None = None,
    reference_image_paths: list[str] | None = None,
    size: str = DEFAULT_SIZE,
    base_url: str | None = None,
    model: str | None = None,
) -> bytes:
    settings = get_model_settings().image if not base_url or not model else None
    image_paths = reference_image_paths or ([reference_image_path] if reference_image_path else [])
    request = ImageGenerationInput(
        mode=ImageGenerationMode.IMAGE_TEXT if image_paths else ImageGenerationMode.TEXT,
        prompt=prompt,
        image_paths=image_paths,
        base_url=base_url or settings.base_url,
        model=model or settings.model_name,
        size=size,
        timeout=PICTUREBOOK_IMAGE_TIMEOUT_SECONDS,
        n=1,
    )
    return generate_image_bytes(request)[0]


def _is_retryable_image_error(exc: Exception) -> bool:
    if isinstance(exc, (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError)):
        return True
    message = str(exc)
    retryable_markers = (
        "unexpected_eof_while_reading",
        "broken pipe",
        "connection reset",
        "remote end closed",
        "timed out",
    )
    if any(marker in message.lower() for marker in retryable_markers):
        return True
    if isinstance(exc, ImageGenerationError) and any(f"HTTP {code}" in message for code in (400, 401, 403, 404, 429)):
        return False
    return False


def _coerce_comic_snapshot(
    language: str,
    config_snapshot: ProductionConfigSnapshot | dict,
) -> ProductionConfigSnapshot:
    if isinstance(config_snapshot, ProductionConfigSnapshot):
        return config_snapshot
    return normalize_delivery_config(language, config_snapshot)


_PAGE_IMAGE_REFERENCE_MODE = "image_text_reference_sheet_v1"


def generate_fairy_tale_page_image_node(
    session,
    *,
    project_id: str,
    delivery_variant_id: str,
    comic_page_id: str,
    config_snapshot: ProductionConfigSnapshot | dict,
    output_relative_dir: str,
    idempotency_key: str,
    force_regenerate: bool = False,
    provider: Callable[..., bytes] | None = None,
    enforce_character_review: bool = False,
    character_reviewer=None,
) -> dict[str, object]:
    variant = get_delivery_variant(session, delivery_variant_id)
    if variant is None or variant.project_id != project_id:
        raise ValueError("delivery variant 不存在")
    _coerce_comic_snapshot(variant.language, config_snapshot)

    page = session.execute(
        select(FairyTaleComicPage).where(FairyTaleComicPage.comic_page_id == comic_page_id)
    ).scalar_one_or_none()
    if page is None:
        raise ValueError(f"comic page {comic_page_id} 不存在")
    episode = session.execute(
        select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == page.episode_id)
    ).scalar_one()
    visual = session.execute(
        select(FairyTaleVisualVersion).where(FairyTaleVisualVersion.visual_version_id == page.visual_version_id)
    ).scalar_one()
    adaptation = session.execute(
        select(StoryAdaptationRecord).where(StoryAdaptationRecord.adaptation_id == episode.adaptation_id)
    ).scalar_one()
    node_key = f"page_image:{page.episode_id}:{comic_page_id}"

    reusable = _reusable_page_image(
        session,
        page,
        project_id=project_id,
        delivery_variant_id=delivery_variant_id,
        idempotency_key=idempotency_key,
        force_regenerate=force_regenerate,
    )
    if reusable is not None:
        return _page_image_node_result(
            session,
            delivery_variant_id,
            episode.episode_no,
            node_key,
            [reusable.asset_id],
            [reusable.asset_id],
            {"image": reusable.path},
        )

    project = get_picturebook_project(session, project_id)
    if project is None:
        raise ValueError("绘本项目不存在")
    from taletoon.model_settings.service import resolve_provider_runtime_config
    from taletoon.picturebook.comic_page_image_service import _prompt, _reference_asset_ids, _reference_sheet_asset

    image_settings = resolve_provider_runtime_config("image")  # canvas from IMAGE_CANVAS_SIZE
    contract = resolve_comic_canvas_contract(page, image_settings)
    if contract is None or contract.expected_aspect_ratio != "16:9":
        raise ComicImageContractError("image_canvas_profile_missing")
    prompt, references = _prompt(session, page, visual, project_id=project_id)
    reference_asset_ids = _reference_asset_ids(references)
    page.reference_asset_ids_json = list(reference_asset_ids)
    reference_sheet_path, reference_hash = _reference_sheet_asset(
        session,
        project_id=project_id,
        visual=visual,
        references=references,
    )
    # Reference metadata is durable before the provider waits, so concurrent
    # local production nodes do not retain SQLite's write lock across I/O.
    session.commit()
    prefix = output_relative_dir.strip("/")
    images_dir = f"{prefix}/images" if prefix else "images"
    # A drawn page is kept until it passes review. If only the review call
    # failed (a dropped connection, a bad key), the retry reuses this exact
    # image instead of paying for a new one; any change to the prompt,
    # references or canvas size changes the key. A page the reviewer rejects
    # is discarded and redrawn once with the reviewer's reasons added to the
    # prompt; if the redraw is rejected too, the node fails with those reasons.
    from taletoon.picturebook import page_review_decisions
    from taletoon.picturebook.comic_character_review import CharacterReviewRejected

    character_review: dict[str, object] | None = None
    request_prompt = prompt
    decision = page_review_decisions.load_decision(project_id, idempotency_key) if enforce_character_review else None
    accepted_image = Path(decision["image_path"]).read_bytes() if decision and decision.get("accepted") else None
    for review_round in range(1 + PAGE_REVIEW_REDRAWS):
        if accepted_image is not None:
            # The person looked at the rejected drawing and accepted it.
            raw_image = accepted_image
            raw_audit = audit_raw_comic_image(raw_image, contract)
            if raw_audit["audit_status"] != "passed":
                raise ComicImageContractError(str(raw_audit["audit_code"]))
            rendered = resize_comic_image_without_crop(raw_image, contract)
            raw_stored = write_project_file(project_id, f"{images_dir}/raw-page-{page.page_no:02d}.png", raw_image)
            image_stored = write_project_file(project_id, f"{images_dir}/page-{page.page_no:02d}.png", rendered)
            character_review = {"status": "human_override", "panels": list(decision.get("failed_panels") or [])}
            page_review_decisions.discard(project_id, idempotency_key)
            break
        draft_key = hashlib.sha256(f"{request_prompt}|{reference_hash}|{contract.requested_size}".encode()).hexdigest()[
            :16
        ]
        draft_relative = f"{images_dir}/drafts/page-{page.page_no:02d}-{draft_key}.png"
        draft_path = get_project_dir(project_id) / draft_relative
        raw_image = draft_path.read_bytes() if draft_path.is_file() else None
        if raw_image is None or audit_raw_comic_image(raw_image, contract)["audit_status"] != "passed":
            raw_image = _request_page_image(
                provider or _default_image_provider_with_reference,
                request_prompt,
                reference_sheet_path,
                contract,
                image_settings,
            )
        raw_audit = audit_raw_comic_image(raw_image, contract)
        if raw_audit["audit_status"] != "passed":
            raise ComicImageContractError(str(raw_audit["audit_code"]))
        write_project_file(project_id, draft_relative, raw_image)
        rendered = resize_comic_image_without_crop(raw_image, contract)
        raw_stored = write_project_file(project_id, f"{images_dir}/raw-page-{page.page_no:02d}.png", raw_image)
        image_stored = write_project_file(project_id, f"{images_dir}/page-{page.page_no:02d}.png", rendered)
        if not enforce_character_review:
            break
        from taletoon.picturebook.comic_character_review import verify_page_character_identity
        from taletoon.picturebook.comic_panel_service import resolve_page_character_contract

        try:
            character_review = verify_page_character_identity(
                image_path=str(image_stored.path),
                panel_contracts=resolve_page_character_contract(session, page)["panel_character_contracts"],
                references=references,
                reviewer=character_reviewer,
                layout=page.layout_template,
            )
            break
        except CharacterReviewRejected as rejected:
            draft_path.unlink(missing_ok=True)  # never review a rejected drawing again
            if review_round >= PAGE_REVIEW_REDRAWS:
                # Keep the last drawing so the person can accept it instead of paying for another.
                page_review_decisions.record_rejection(project_id, idempotency_key, raw_image, rejected.failed_panels)
                raise
            request_prompt = (
                f"{prompt}\n\nCORRECTION — a reviewer rejected the previous drawing of this page. "
                f"Match the character reference sheet exactly (outfit colours, hair, headwear, props). {rejected.correction_note()}"
            )
    prompt = request_prompt

    def shared_metadata() -> dict[str, object]:
        return {
            "adaptation_id": adaptation.adaptation_id,
            "visual_version_id": visual.visual_version_id,
            "comic_page_id": page.comic_page_id,
            "episode_id": page.episode_id,
            "reference_mode": _PAGE_IMAGE_REFERENCE_MODE,
            "reference_asset_ids": list(reference_asset_ids),
            "reference_set_hash": reference_hash,
            "delivery_variant_id": delivery_variant_id,
            "idempotency_key": idempotency_key,
            "output_relative_dir": prefix,
        }

    raw_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.RAW_IMAGE,
        path=str(raw_stored.path),
        mime_type="image/png",
        provider="image_provider",
        prompt=prompt,
        metadata=comic_image_audit_metadata(
            **shared_metadata(),
            asset_role=AssetType.RAW_IMAGE.value,
            requested_size=contract.requested_size,
            actual_size=raw_audit["actual_size"],
            render_size=list(contract.render_size),
            expected_aspect_ratio=contract.expected_aspect_ratio,
            fit_strategy=contract.fit_strategy,
            audit_status=raw_audit["audit_status"],
            audit_code=raw_audit["audit_code"],
            provider_reference_asset_ids=list(reference_asset_ids),
        ),
    )
    image_asset = create_picturebook_asset(
        session,
        project_id=project_id,
        asset_type=AssetType.IMAGE,
        path=str(image_stored.path),
        mime_type="image/png",
        provider="image_provider",
        prompt=prompt,
        metadata=comic_asset_metadata(
            **shared_metadata(),
            raw_asset_id=raw_asset.asset_id,
            resolution={"width": contract.render_size[0], "height": contract.render_size[1]},
            character_review=character_review,
        ),
    )
    page.image_asset_id = image_asset.asset_id
    page.visual_audit_json = {
        "status": "passed",
        "code": "",
        "actual_size": raw_audit["actual_size"],
        "render_size": list(contract.render_size),
        "reference_mode": _PAGE_IMAGE_REFERENCE_MODE,
        "reference_asset_ids": list(reference_asset_ids),
        "character_review": character_review or {"status": "not_required"},
    }
    return _page_image_node_result(
        session,
        delivery_variant_id,
        episode.episode_no,
        node_key,
        [image_asset.asset_id, raw_asset.asset_id],
        [],
        {"image": str(image_stored.path), "raw_image": str(raw_stored.path)},
    )


def _reusable_page_image(
    session, page, *, project_id: str, delivery_variant_id: str, idempotency_key: str, force_regenerate: bool
):
    """The page's shared confirmed image, else an idempotent asset from an earlier run of this node."""
    # Delivery variants share the confirmed visual page asset. Their
    # idempotency keys are intentionally variant-scoped, so checking only the
    # node key would regenerate the same paid image for Chinese delivery.
    if page.image_asset_id and not force_regenerate:
        shared_asset = session.execute(
            select(PicturebookAsset).where(
                PicturebookAsset.asset_id == page.image_asset_id,
                PicturebookAsset.project_id == project_id,
            )
        ).scalar_one_or_none()
        if shared_asset is not None:
            return shared_asset
    return find_reusable_asset(session, idempotency_key, delivery_variant_id=delivery_variant_id)


def _page_image_node_result(
    session,
    delivery_variant_id: str,
    episode_no: int,
    node_key: str,
    artifact_ids: list[str],
    reused_asset_ids: list[str],
    output_paths: dict[str, str],
) -> dict[str, object]:
    report = record_fairy_tale_production_node_report(
        session,
        delivery_variant_id=delivery_variant_id,
        episode_no=episode_no,
        node_type="comic_page_image",
        node_key=node_key,
        artifact_ids=artifact_ids,
        reused_asset_ids=reused_asset_ids,
        output_paths=output_paths,
    )
    return {
        "status": report["status"],
        "artifact_ids": artifact_ids,
        "reused_asset_ids": reused_asset_ids,
        "output_paths": output_paths,
        "report": report,
    }


def _request_page_image(provider, prompt: str, reference_sheet_path: str, contract, image_settings) -> bytes:
    """Call the provider with the composite reference sheet, retrying transient errors.

    The composite sheet is the approved, labeled reference contract. Sending
    every individual source sheet expands provider similarity-policy exposure
    without adding identity information to the generation request.
    """
    from taletoon.picturebook.comic_page_image_service import (
        _call_provider,
        _is_content_policy_violation,
        _policy_safe_page_prompt,
    )

    request = {
        "reference_image_path": reference_sheet_path,
        "reference_image_paths": [reference_sheet_path],
        "size": contract.requested_size,
        "base_url": getattr(image_settings, "base_url", None) if image_settings is not None else None,
        "model": getattr(image_settings, "model_name", None) if image_settings is not None else None,
    }
    raw_image = None
    last_error: Exception | None = None
    for attempt in range(1, PICTUREBOOK_IMAGE_MAX_ATTEMPTS + 1):
        try:
            try:
                raw_image = _call_provider(provider, prompt, **request)
            except Exception as exc:
                if not _is_content_policy_violation(exc):
                    raise
                # The provider can reject the descriptive names in a prompt
                # even when the attached references are approved original
                # design sheets. Retry with a policy-safe prompt while
                # retaining those references so identity and canvas checks
                # remain meaningful.
                raw_image = _call_provider(provider, _policy_safe_page_prompt(prompt), **request)
            break
        except Exception as exc:
            last_error = exc
            if attempt >= PICTUREBOOK_IMAGE_MAX_ATTEMPTS or not _is_retryable_image_error(exc):
                raise
    if raw_image is None:
        raise last_error or ImageGenerationError("图片生成返回空结果")
    return raw_image
