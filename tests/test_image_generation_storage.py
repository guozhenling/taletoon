from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.image_generation.schemas import ImageGenerationInput, ImageGenerationMode
from taletoon.image_generation.storage import resolve_generated_image, save_generated_images
from taletoon.picturebook.comic_asset_repository import comic_image_audit_metadata
from taletoon.picturebook.repositories import create_picturebook_asset
from taletoon.picturebook.schemas import AssetType

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png"


def test_save_generated_images_writes_png_and_returns_download_url(tmp_path: Path) -> None:
    request = ImageGenerationInput(
        mode=ImageGenerationMode.TEXT,
        prompt="a quiet room",
        model="gpt-image-2",
        size="1024x1024",
    )

    images = save_generated_images([PNG_BYTES], request, output_dir=tmp_path)

    assert len(images) == 1
    generated = images[0]
    assert generated.filename.endswith(".png")
    assert generated.mode == "text"
    assert generated.model == "gpt-image-2"
    assert generated.size == "1024x1024"
    assert generated.download_url == f"/images/generated/{generated.filename}"
    assert (tmp_path / generated.filename).read_bytes() == PNG_BYTES


def test_save_generated_images_uses_numbered_names_for_multiple_outputs(tmp_path: Path) -> None:
    request = ImageGenerationInput(mode=ImageGenerationMode.TEXT, prompt="storyboard")

    images = save_generated_images([PNG_BYTES, PNG_BYTES], request, output_dir=tmp_path)

    assert len(images) == 2
    assert images[0].filename != images[1].filename
    assert (tmp_path / images[0].filename).exists()
    assert (tmp_path / images[1].filename).exists()


def test_resolve_generated_image_rejects_path_traversal(tmp_path: Path) -> None:
    assert resolve_generated_image("../secret.png", output_dir=tmp_path) is None
    assert resolve_generated_image("nested/secret.png", output_dir=tmp_path) is None


def test_resolve_generated_image_returns_existing_file(tmp_path: Path) -> None:
    image_path = tmp_path / "20260715-153012-text-abcdef.png"
    image_path.write_bytes(PNG_BYTES)

    assert resolve_generated_image(image_path.name, output_dir=tmp_path) == image_path.resolve()


def test_comic_image_audit_metadata_records_raw_asset_contract() -> None:
    metadata = comic_image_audit_metadata(
        adaptation_id="adaptation",
        visual_version_id="visual",
        comic_page_id="page",
        asset_role=AssetType.RAW_IMAGE.value,
        requested_size="1920x1080",
        actual_size=[1024, 1024],
        render_size=[1920, 1080],
        expected_aspect_ratio="16:9",
        fit_strategy="resize_only_no_crop",
        audit_status="failed",
        audit_code="image_aspect_ratio_mismatch",
        provider_reference_asset_ids=["sheet-old-man", "sheet-fairy-wife"],
        reference_set_hash="refs-v1",
        prompt_asset_id="prompt-asset",
        provider_profile_id="provider-profile",
    )

    assert AssetType.RAW_IMAGE.value == "raw_image"
    assert {
        key: metadata[key]
        for key in (
            "asset_role",
            "requested_size",
            "actual_size",
            "render_size",
            "expected_aspect_ratio",
            "fit_strategy",
            "audit_status",
            "audit_code",
            "provider_reference_asset_ids",
            "reference_set_hash",
            "prompt_asset_id",
            "provider_profile_id",
        )
    } == {
        "asset_role": "raw_image",
        "requested_size": "1920x1080",
        "actual_size": [1024, 1024],
        "render_size": [1920, 1080],
        "expected_aspect_ratio": "16:9",
        "fit_strategy": "resize_only_no_crop",
        "audit_status": "failed",
        "audit_code": "image_aspect_ratio_mismatch",
        "provider_reference_asset_ids": ["sheet-old-man", "sheet-fairy-wife"],
        "reference_set_hash": "refs-v1",
        "prompt_asset_id": "prompt-asset",
        "provider_profile_id": "provider-profile",
    }


def test_raw_image_audit_metadata_round_trips_through_picturebook_asset() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    metadata = comic_image_audit_metadata(
        adaptation_id="adaptation",
        visual_version_id="visual",
        comic_page_id="page",
        asset_role=AssetType.RAW_IMAGE.value,
        requested_size="1920x1080",
        actual_size=[1024, 1024],
        render_size=[1920, 1080],
        expected_aspect_ratio="16:9",
        fit_strategy="resize_only_no_crop",
        audit_status="failed",
        audit_code="image_aspect_ratio_mismatch",
        provider_reference_asset_ids=["sheet-old-man", "sheet-fairy-wife"],
        reference_set_hash="refs-v1",
        prompt_asset_id="prompt-asset",
        provider_profile_id="provider-profile",
    )
    with Session(engine) as session:
        asset = create_picturebook_asset(
            session,
            project_id="project",
            asset_type=AssetType.RAW_IMAGE,
            path="/tmp/raw-image.png",
            metadata=metadata,
        )
        session.commit()
        asset_id = asset.asset_id
        session.expire_all()

        reloaded = session.query(taletoon.db.models.PicturebookAsset).filter_by(asset_id=asset_id).one()

        assert reloaded.asset_type == AssetType.RAW_IMAGE.value
        assert reloaded.asset_metadata == metadata
