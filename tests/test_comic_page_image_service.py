from io import BytesIO
import json
from pathlib import Path
import urllib.error

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleVisualVersion,
    ModelSetting,
    PicturebookAsset,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
)
from taletoon.image_generation.client import ImageGenerationError
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.comic_page_image_service import (
    _character_reference_assets,
    _policy_safe_page_prompt,
    _prompt,
    generate_comic_page_images,
)
from taletoon.picturebook.comic_panel_service import (
    canonicalize_character_contract,
    normalize_comic_page_character_ids,
    resolve_page_character_contract,
)
from taletoon.picturebook.image_pipeline import ComicImageContractError, resolve_comic_canvas_contract


def _png() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xff\xff?"
        b"\x00\x05\xfe\x02\xfeA\xe2!\xbc\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def test_policy_safe_page_prompt_removes_named_reference_identity() -> None:
    prompt = json.dumps(
        {
            "format": "landscape 16:9 comic page",
            "style_preset": "european_fairy_tale_comic_v1",
            "character_reference_assets": [
                {
                    "character_id": "aladdin",
                    "design": {"name": "Aladdin", "role": "famous hero"},
                }
            ],
            "panels": [
                {
                    "number": 1,
                    "action": "Aladdin meets his mother",
                    "characters": ["aladdin"],
                    "character_contract": {
                        "required_character_ids": ["aladdin"],
                        "forbidden_character_ids": ["mother"],
                    },
                }
            ],
        },
        ensure_ascii=False,
    )

    safe_prompt = _policy_safe_page_prompt(prompt)

    assert "original fictional" in safe_prompt
    assert "character_reference_assets" not in safe_prompt
    assert "Aladdin" not in safe_prompt
    assert "aladdin" not in safe_prompt
    assert "the original parent" in safe_prompt
    assert "reference sheet" in safe_prompt
    assert "visual identity" in safe_prompt


def make_png(width: int, height: int) -> bytes:
    image = Image.new("RGB", (width, height), "#8fb5d8")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


VALID_LANDSCAPE = make_png(1920, 1080)
INVALID_SQUARE = make_png(1024, 1024)
ALTERNATE_LANDSCAPE = make_png(1600, 900)
NEAR_LANDSCAPE = make_png(1672, 941)


def configure_canvas_profile(session, *, size: str = "1920x1080") -> None:
    session.add(
        ModelSetting(
            model_type="image",
            provider="openai_compatible",
            base_url="https://example.test",
            model_name="gpt-image-2",
            strategy_json={
                "image_canvas_profile": {
                    "profile_id": "test-exact-landscape",
                    "supported_sizes": [size],
                    "comic_landscape_size": size,
                    "enforce_exact_aspect_ratio": True,
                    "allow_letterbox": False,
                    "allow_crop": False,
                }
            },
        )
    )


def _seed_integrity_page(session, tmp_path, *, page_id: str = "integrity-page", page_no: int = 1) -> FairyTaleComicPage:
    session.add(PicturebookProject(project_id="integrity-project", title="old man and fairy wife", target_word=""))
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="integrity-visual",
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={"aspect_ratio": "16:9"},
        )
    )
    for character_id in ("char_old_man", "char_fairy_wife", "char_eldest_brother", "char_second_brother"):
        image_path = tmp_path / f"{character_id}.png"
        image_path.write_bytes(VALID_LANDSCAPE)
        asset_id = f"{character_id}-asset"
        session.add(
            PicturebookAsset(
                asset_id=asset_id,
                project_id="integrity-project",
                asset_type="image",
                path=str(image_path),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="integrity-adaptation",
                    visual_version_id="integrity-visual",
                    character_id=character_id,
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id=f"{character_id}-sheet",
                visual_version_id="integrity-visual",
                character_id=character_id,
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": character_id},
                asset_ids_json={"sheet": asset_id},
                status="approved",
            )
        )
    page = FairyTaleComicPage(
        comic_page_id=page_id,
        episode_id="integrity-episode",
        visual_version_id="integrity-visual",
        page_no=page_no,
        layout_template="landscape_quad_v2",
        canvas_aspect_ratio="16:9",
        panel_aspect_ratio="16:9",
        status="confirmed",
    )
    session.add(page)
    for panel_no in range(1, 5):
        session.add(
            FairyTaleComicPanel(
                panel_id=f"{page_id}-panel-{panel_no}",
                comic_page_id=page_id,
                panel_no=panel_no,
                crop_rect_json={"x": 0, "y": 0, "width": 0.5, "height": 0.5},
                character_ids_json=["char_old_man", "char_fairy_wife"],
                action="char_old_man asks char_fairy_wife to travel with him",
                state_snapshot_json={
                    "required_character_ids": ["char_old_man", "char_fairy_wife"],
                    "forbidden_character_ids": ["char_eldest_brother", "char_second_brother"],
                },
            )
        )
    return page


def test_landscape_page_uses_canvas_profile_size(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    prompts: list[str] = []
    request_sizes: list[str | None] = []

    def provider(prompt: str, *, size: str | None = None, **kwargs) -> bytes:  # noqa: ANN003
        prompts.append(prompt)
        request_sizes.append(size)
        return VALID_LANDSCAPE

    with Session(engine) as session:
        _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert prompts
        assert request_sizes == ["1920x1080"]


def test_near_16_9_provider_result_is_normalized_without_crop(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=lambda prompt, **kwargs: NEAR_LANDSCAPE,
        )

        assert result["generated"] == 1
        asset = session.query(PicturebookAsset).filter_by(asset_id=result["asset_ids"][0]).one()
        with Image.open(asset.path) as image:
            assert image.size == (1920, 1080)
        raw = session.query(PicturebookAsset).filter_by(asset_type="raw_image").one()
        assert raw.asset_metadata["actual_size"] == [1672, 941]
        assert raw.asset_metadata["audit_status"] == "passed"
        assert raw.asset_metadata["aspect_ratio_normalized"] is True
        assert page.visual_audit_json["status"] == "passed"
        assert page.visual_audit_json["aspect_ratio_normalized"] is True


def test_comic_page_generation_emits_page_progress(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    events: list[tuple[str, str, str, dict | None]] = []

    with Session(engine) as session:
        _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=lambda prompt, **kwargs: VALID_LANDSCAPE,
            progress=lambda stage, level, message, details=None: events.append((stage, level, message, details)),
        )

    assert result["generated"] == 1
    messages = [event[2] for event in events]
    assert any("第 1/1 页" in message and "正在生成" in message for message in messages)
    assert any("第 1/1 页" in message and "生成完成" in message for message in messages)
    assert all(event[3]["page_no"] == 1 for event in events if event[3])


def test_landscape_page_without_canvas_profile_blocks_before_provider(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    provider_calls = 0

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        nonlocal provider_calls
        provider_calls += 1
        return VALID_LANDSCAPE

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert provider_calls == 0
        assert result["failed_page_details"] == [
            {
                "comic_page_id": page.comic_page_id,
                "page_no": page.page_no,
                "code": "image_canvas_profile_missing",
                "error": "image_canvas_profile_missing",
            }
        ]


def test_existing_legacy_image_skips_before_canvas_profile_preflight(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    provider_calls = 0

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        nonlocal provider_calls
        provider_calls += 1
        return VALID_LANDSCAPE

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        legacy_path = tmp_path / "legacy.png"
        legacy_path.write_bytes(VALID_LANDSCAPE)
        session.add(
            PicturebookAsset(
                asset_id="legacy-page-image",
                project_id="integrity-project",
                asset_type="image",
                path=str(legacy_path),
                asset_metadata={},
            )
        )
        page.image_asset_id = "legacy-page-image"
        page.visual_audit_json = {"status": "legacy"}
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["skipped"] == 1
        assert result["legacy_unverified_pages"] == [page.comic_page_id]
        assert result["failed_pages"] == []
        assert provider_calls == 0
        assert page.prompt_asset_id is None
        assert page.visual_audit_json == {"status": "legacy"}
        assert session.query(PicturebookAsset).filter_by(project_id="integrity-project").count() == 5


def test_landscape_retry_uses_initial_canvas_contract_after_settings_change(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    request_sizes: list[str | None] = []

    def provider(prompt: str, *, size: str | None = None, **kwargs) -> bytes:  # noqa: ANN003
        request_sizes.append(size)
        if len(request_sizes) == 1:
            setting = session.query(ModelSetting).filter_by(model_type="image").one()
            setting.strategy_json = {
                "image_canvas_profile": {
                    "profile_id": "changed-profile",
                    "supported_sizes": ["1920x1080"],
                    "comic_landscape_size": "1920x1080",
                    "enforce_exact_aspect_ratio": True,
                    "allow_letterbox": False,
                    "allow_crop": False,
                }
            }
            session.commit()
            raise urllib.error.URLError("temporary network failure")
        return ALTERNATE_LANDSCAPE

    with Session(engine) as session:
        _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session, size="1600x900")
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert request_sizes == ["1600x900", "1600x900"]


def test_raw_write_failure_has_stable_failure_code(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    from taletoon.picturebook import comic_page_image_service as service

    original_write_project_file = service.write_project_file

    def fail_raw_write(project_id: str, relative_path: str, data: bytes):
        if "/raw/" in relative_path:
            raise OSError("disk full")
        return original_write_project_file(project_id, relative_path, data)

    monkeypatch.setattr(service, "write_project_file", fail_raw_write)

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=lambda *_args, **_kwargs: VALID_LANDSCAPE,
        )

        assert result["generated"] == 0
        assert result["failed_page_details"][0]["code"] == "image_raw_asset_write_failed"
        assert page.visual_audit_json["status"] == "failed"
        assert page.visual_audit_json["code"] == "image_raw_asset_write_failed"
        assert session.query(PicturebookAsset).filter_by(asset_type="raw_image").count() == 0


def test_square_provider_result_is_preserved_as_raw_and_blocked(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        return INVALID_SQUARE

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert page.image_asset_id is None
        assert result["failed_page_details"][0]["code"] == "image_aspect_ratio_mismatch"
        raw_assets = session.query(PicturebookAsset).filter_by(asset_type="raw_image").all()
        assert len(raw_assets) == 1
        raw_path = Path(raw_assets[0].path)
        assert raw_path.is_file()
        assert raw_path.read_bytes() == INVALID_SQUARE
        with Image.open(raw_path) as actual, Image.open(BytesIO(INVALID_SQUARE)) as expected:
            assert actual.size == (1024, 1024)
            assert actual.size == expected.size
            assert actual.mode == expected.mode
            assert actual.tobytes() == expected.tobytes()
        assert raw_assets[0].asset_metadata["actual_size"] == [1024, 1024]
        assert raw_assets[0].asset_metadata["audit_status"] == "failed"
        assert raw_assets[0].asset_metadata["audit_code"] == "image_aspect_ratio_mismatch"
        assert session.query(PicturebookAsset).filter_by(asset_type="image").count() == 4
        assert page.visual_audit_json["status"] == "failed"
        assert page.visual_audit_json["code"] == "image_aspect_ratio_mismatch"


def test_named_actor_missing_from_panel_contract_blocks_production(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    provider_calls = 0

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        nonlocal provider_calls
        provider_calls += 1
        return VALID_LANDSCAPE

    with Session(engine) as session:
        page = _seed_integrity_page(session, tmp_path)
        configure_canvas_profile(session)
        panel = session.query(FairyTaleComicPanel).filter_by(comic_page_id=page.comic_page_id).first()
        assert panel is not None
        panel.character_ids_json = ["char_old_man"]
        panel.action = "char_old_man asks char_fairy_wife to travel with him"
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert provider_calls == 0
        assert result["failed_page_details"]
        assert "named_character_not_whitelisted" in result["failed_page_details"][0]["error"]


def test_identical_reference_sets_reuse_one_diagnostic_asset(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        return ALTERNATE_LANDSCAPE

    with Session(engine) as session:
        _seed_integrity_page(session, tmp_path, page_id="integrity-page-1", page_no=1)
        configure_canvas_profile(session)
        second_page = FairyTaleComicPage(
            comic_page_id="integrity-page-2",
            episode_id="integrity-episode",
            visual_version_id="integrity-visual",
            page_no=2,
            layout_template="landscape_quad_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            status="confirmed",
        )
        session.add(second_page)
        for panel_no in range(1, 5):
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"integrity-page-2-panel-{panel_no}",
                    comic_page_id="integrity-page-2",
                    panel_no=panel_no,
                    crop_rect_json={"x": 0, "y": 0, "width": 0.5, "height": 0.5},
                    character_ids_json=["char_old_man", "char_fairy_wife"],
                    action="char_old_man asks char_fairy_wife to travel with him",
                    state_snapshot_json={
                        "required_character_ids": ["char_old_man", "char_fairy_wife"],
                        "forbidden_character_ids": ["char_eldest_brother", "char_second_brother"],
                    },
                )
            )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="integrity-project",
            adaptation_id="integrity-adaptation",
            visual_version_id="integrity-visual",
            episode_id="integrity-episode",
            provider=provider,
        )

        assert result["generated"] == 2
        pages = (
            session.query(FairyTaleComicPage)
            .filter(FairyTaleComicPage.comic_page_id.in_(["integrity-page-1", "integrity-page-2"]))
            .order_by(FairyTaleComicPage.page_no)
            .all()
        )
        assert len(pages) == 2
        assets = (
            session.query(PicturebookAsset)
            .filter(PicturebookAsset.asset_id.in_([page.image_asset_id for page in pages]))
            .all()
        )
        assert len(assets) == 2
        diagnostic_paths = {asset.asset_metadata["reference_sheet_path"] for asset in assets}
        reference_hashes = {asset.asset_metadata["reference_set_hash"] for asset in assets}
        assert len(diagnostic_paths) == 1
        assert len(reference_hashes) == 1
        diagnostic_assets = [
            asset
            for asset in session.query(PicturebookAsset).all()
            if asset.asset_metadata.get("asset_role") == "reference_sheet"
            and asset.asset_metadata.get("reference_set_hash") in reference_hashes
        ]
        assert len(diagnostic_assets) == 1
        diagnostic_asset = diagnostic_assets[0]
        diagnostic_path = Path(diagnostic_asset.path)
        assert diagnostic_path.is_file()
        assert diagnostic_asset.path == next(iter(diagnostic_paths))
        assert diagnostic_asset.asset_metadata["reference_set_hash"] == next(iter(reference_hashes))


def test_comic_page_image_generation_uses_only_current_page_characters(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'picturebook.db'}",
        connect_args={"timeout": 1},
        future=True,
    )
    Base.metadata.create_all(engine)
    prompts: list[str] = []

    def provider(prompt: str) -> bytes:
        prompts.append(prompt)
        # A model request must not hold the picturebook write transaction. This
        # concurrent settings update would be locked by the old implementation.
        with Session(engine) as settings_session:
            setting = settings_session.query(ModelSetting).filter_by(model_type="image").one()
            setting.model_name = "gpt-image-updated"
            settings_session.commit()
        return _png()

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="三只小猪", target_word=""))
        session.add(
            ModelSetting(
                model_type="image",
                provider="openai_compatible",
                base_url="https://example.test",
                model_name="gpt-image-2",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add_all(
            [
                PicturebookAsset(
                    asset_id="a",
                    project_id="project",
                    page_id=None,
                    asset_type="image",
                    path=str(sheet_image),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation", visual_version_id="visual", character_id="pig_three"
                    ),
                ),
                PicturebookAsset(
                    asset_id="d",
                    project_id="project",
                    page_id=None,
                    asset_type="image",
                    path=str(sheet_image),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation", visual_version_id="visual", character_id="wolf"
                    ),
                ),
            ]
        )
        session.add_all(
            [
                FairyTaleCharacterDesignSheet(
                    sheet_id="sheet-pig",
                    visual_version_id="visual",
                    character_id="pig_three",
                    form_key="default",
                    is_recurring=True,
                    design_spec_json={"name": "第三只小猪"},
                    asset_ids_json={"sheet": "a"},
                    status="approved",
                ),
                FairyTaleCharacterDesignSheet(
                    sheet_id="sheet-wolf",
                    visual_version_id="visual",
                    character_id="wolf",
                    form_key="default",
                    is_recurring=True,
                    design_spec_json={"name": "狼"},
                    asset_ids_json={"sheet": "d"},
                    status="approved",
                ),
            ]
        )
        page = FairyTaleComicPage(
            comic_page_id="page-1",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
        session.add(page)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page-1",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 0.5},
                character_ids_json=["pig_three"],
                action="第三只小猪砌砖墙",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(prompts) == 1
        assert "Pig Three" in prompts[0]
        assert "Wolf" not in prompts[0] and "wolf" not in prompts[0]
        assert page.image_asset_id


def test_v3_image_prompt_records_landscape_quad_and_prompt_asset(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        assert "four equal 16:9 panels in a 2x2 grid" in prompt
        assert "Panel 4 (bottom-right):" in prompt
        return VALID_LANDSCAPE

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-v3",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation-v3",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={"aspect_ratio": "16:9"},
            )
        )
        image = tmp_path / "sheet.png"
        image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset", project_id="project", asset_type="image", path=str(image), asset_metadata={}
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="hero",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Hero"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page-v3",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_quad_v2",
            status="confirmed",
        )
        session.add(page)
        for number in range(1, 5):
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"panel-v3-{number}",
                    comic_page_id="page-v3",
                    panel_no=number,
                    crop_rect_json={"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5},
                    character_ids_json=["hero"],
                    action=f"动作 {number}",
                    state_snapshot_json={},
                )
            )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation-v3",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert page.prompt_asset_id
        assert page.reference_asset_ids_json == ["sheet-asset"]


def test_v3_landscape_single_uses_exact_canvas_and_full_frame_prompt(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-v3",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
            )
        )
        visual = FairyTaleVisualVersion(
            visual_version_id="visual",
            project_id="project",
            adaptation_id="adaptation-v3",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={"aspect_ratio": "16:9"},
        )
        session.add(visual)
        image = tmp_path / "sheet.png"
        image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset", project_id="project", asset_type="image", path=str(image), asset_metadata={}
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="hero",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Hero"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page-v3-single",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_single_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            status="confirmed",
        )
        session.add(page)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-v3-single",
                comic_page_id="page-v3-single",
                panel_no=1,
                crop_rect_json={"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                character_ids_json=["hero"],
                action="动作",
                state_snapshot_json={},
            )
        )
        session.flush()

        settings = session.query(ModelSetting).filter_by(model_type="image").one()
        contract = resolve_comic_canvas_contract(page, settings)
        prompt, _ = _prompt(session, page, visual, project_id="project")

        assert contract is not None
        assert contract.expected_aspect_ratio == "16:9"
        assert "One complete 16:9 landscape story image; do not split it into panels." in prompt
        assert "Scene:" in prompt and "Panel 2" not in prompt
        assert "appears in this panel" in prompt or "No named character appears" in prompt


def test_v3_comic_page_image_is_normalized_to_landscape_canvas(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        return ALTERNATE_LANDSCAPE

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-v3",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation-v3",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={"aspect_ratio": "16:9"},
            )
        )
        image = tmp_path / "sheet.png"
        image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset", project_id="project", asset_type="image", path=str(image), asset_metadata={}
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="hero",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Hero"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page-v3",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_quad_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            status="confirmed",
        )
        session.add(page)
        for number in range(1, 5):
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"panel-v3-{number}",
                    comic_page_id="page-v3",
                    panel_no=number,
                    crop_rect_json={"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5},
                    character_ids_json=["hero"],
                    action=f"动作 {number}",
                    state_snapshot_json={},
                )
            )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation-v3",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        asset = session.query(PicturebookAsset).filter_by(asset_id=result["asset_ids"][0]).one()
        assert asset is not None
        with Image.open(asset.path) as output:
            assert output.size == (1920, 1080)
        assert asset.asset_metadata["actual_size"] == [1600, 900]
        assert asset.asset_metadata["fit_strategy"] == "resize_only_no_crop"


def test_v3_comic_page_preserves_unaudited_portrait_asset_as_legacy(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls = {"count": 0}

    def provider(prompt: str) -> bytes:
        calls["count"] += 1
        return VALID_LANDSCAPE

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-v3",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation-v3",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={"aspect_ratio": "16:9"},
            )
        )
        image = tmp_path / "sheet.png"
        image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset", project_id="project", asset_type="image", path=str(image), asset_metadata={}
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="hero",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Hero"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page-v3",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_quad_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            status="confirmed",
        )
        session.add(page)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-v3",
                comic_page_id="page-v3",
                panel_no=1,
                crop_rect_json={"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5},
                character_ids_json=["hero"],
                action="动作",
                state_snapshot_json={},
            )
        )
        portrait = tmp_path / "old.png"
        Image.new("RGB", (1080, 1920), "white").save(portrait)
        session.add(
            PicturebookAsset(
                asset_id="old-image",
                project_id="project",
                asset_type="image",
                path=str(portrait),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation-v3",
                    visual_version_id="visual",
                    comic_page_id="page-v3",
                    reference_mode="image_text_reference_sheet_v1",
                    reference_asset_ids=["sheet-asset"],
                ),
            )
        )
        page.image_asset_id = "old-image"
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation-v3",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert result["skipped"] == 1
        assert result["legacy_unverified_pages"] == ["page-v3"]
        assert calls["count"] == 0
        assert page.image_asset_id == "old-image"


def test_comic_page_image_retry_only_selected_page(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="a",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "a"},
                status="approved",
            )
        )
        for number in (1, 2):
            session.add(
                FairyTaleComicPage(
                    comic_page_id=f"page-{number}",
                    episode_id="episode",
                    visual_version_id="visual",
                    page_no=number,
                    layout_template="stacked_double",
                    status="confirmed",
                )
            )
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"panel-{number}",
                    comic_page_id=f"page-{number}",
                    panel_no=1,
                    crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 0.5},
                    character_ids_json=["frog_prince"],
                    action=f"动作 {number}",
                    state_snapshot_json={},
                )
            )
        session.commit()
        generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )
        calls.clear()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            comic_page_ids=["page-2"],
            regenerate=True,
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(calls) == 1
        assert "动作 2" in calls[0]


def test_comic_page_image_records_character_reference_assets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        assert "Cast (match each one exactly to the attached reference sheet):" in prompt
        assert "- Frog Prince" in prompt
        # Asset ids are tracked in the image metadata, never sent to the model.
        assert "sheet-asset" not in prompt
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "frog-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince", form_key="frog"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        asset = (
            session.query(PicturebookAsset).filter_by(asset_type="image").order_by(PicturebookAsset.id.desc()).first()
        )
        assert asset is not None
        assert asset.asset_metadata["reference_mode"] == "image_text_reference_sheet_v1"
        assert asset.asset_metadata["reference_asset_ids"] == ["sheet-asset"]
        assert "comic-v1/reference-sets/" in asset.asset_metadata["reference_sheet_path"]


def test_comic_page_image_writes_episode_scoped_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str, reference_image_path: str | None = None) -> bytes:
        assert reference_image_path is not None
        assert "comic-v2/reference-sets/" in reference_image_path
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "frog-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=2,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince", form_key="frog"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode-two",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode-two",
            provider=provider,
        )

        assert result["generated"] == 1
        asset = (
            session.query(PicturebookAsset).filter_by(asset_type="image").order_by(PicturebookAsset.id.desc()).first()
        )
        assert asset is not None
        assert asset.path.endswith("outputs/picturebooks/project/comic-v2/episodes/episode-two/pages/page/image.png")


def test_comic_page_image_passes_individual_character_reference_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received = {}

    def provider(
        prompt: str, reference_image_path: str | None = None, reference_image_paths: list[str] | None = None
    ) -> bytes:
        received["reference_image_path"] = reference_image_path
        received["reference_image_paths"] = reference_image_paths
        return _png()

    with Session(engine) as session:
        frog_sheet = tmp_path / "frog-sheet.png"
        king_sheet = tmp_path / "king-sheet.png"
        frog_sheet.write_bytes(_png())
        king_sheet.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="frog-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(frog_sheet),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince", form_key="frog"
                ),
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="king-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(king_sheet),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="king", form_key="default"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="frog-sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "frog-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="king-sheet",
                visual_version_id="visual",
                character_id="king",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "国王"},
                asset_ids_json={"sheet": "king-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["king"],
                action="国王说话",
                state_snapshot_json={
                    "character_contract": {
                        "required_character_ids": ["king"],
                        "forbidden_character_ids": [],
                        "named_actor_ids": [],
                        "background_extras": "none",
                        "scene_role": "arrival",
                    }
                },
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert "/reference-sets/" in received["reference_image_path"]
        assert received["reference_image_paths"] == [str(king_sheet)]


def test_page_contract_keeps_panel_forbidden_characters_scoped_to_each_panel() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_quad_v2",
            status="confirmed",
        )
        session.add(page)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={},
                character_ids_json=["hero"],
                action="hero leaves",
                state_snapshot_json={
                    "character_contract": {
                        "required_character_ids": ["hero"],
                        "forbidden_character_ids": ["king"],
                    }
                },
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-2",
                comic_page_id="page",
                panel_no=2,
                crop_rect_json={},
                character_ids_json=["hero", "king"],
                action="hero meets king",
                state_snapshot_json={
                    "character_contract": {
                        "required_character_ids": ["hero", "king"],
                        "forbidden_character_ids": [],
                    }
                },
            )
        )
        session.commit()

        contract = resolve_page_character_contract(session, page)

    assert contract["required_character_ids"] == ["hero", "king"]
    assert contract["reference_character_ids"] == ["hero", "king"]
    assert contract["forbidden_character_ids"] == []
    assert contract["panel_character_contracts"] == [
        {"panel_no": 1, "required_character_ids": ["hero"], "forbidden_character_ids": ["king"]},
        {"panel_no": 2, "required_character_ids": ["hero", "king"], "forbidden_character_ids": []},
    ]


def test_comic_page_rejects_ambiguous_character_forms_before_provider(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    provider_calls = 0

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        nonlocal provider_calls
        provider_calls += 1
        return VALID_LANDSCAPE

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        for form_key, asset_id in (("frog", "frog-asset"), ("prince", "prince-asset")):
            image_path = tmp_path / f"{form_key}.png"
            image_path.write_bytes(VALID_LANDSCAPE)
            session.add(
                PicturebookAsset(
                    asset_id=asset_id,
                    project_id="project",
                    asset_type="image",
                    path=str(image_path),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation",
                        visual_version_id="visual",
                        character_id="frog_prince",
                        form_key=form_key,
                    ),
                )
            )
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"{form_key}-sheet",
                    visual_version_id="visual",
                    character_id="frog_prince",
                    form_key=form_key,
                    is_recurring=True,
                    design_spec_json={"name": form_key},
                    asset_ids_json={"sheet": asset_id},
                    status="approved",
                )
            )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙王子出现",
                state_snapshot_json={
                    "character_contract": {
                        "required_character_ids": ["frog_prince"],
                        "required_character_forms": {},
                        "forbidden_character_ids": [],
                    },
                },
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert provider_calls == 0
        assert result["failed_page_details"][0]["code"] == "character_contract_invalid"


def _seed_single_hero_page(session: Session, tmp_path: Path) -> None:
    """One confirmed page with one recurring, approved hero reference sheet."""
    session.add(PicturebookProject(project_id="project", title="故事", target_word=""))
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual",
            project_id="project",
            adaptation_id="adaptation",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    image_path = tmp_path / "hero.png"
    image_path.write_bytes(VALID_LANDSCAPE)
    session.add(
        PicturebookAsset(
            asset_id="hero-asset",
            project_id="project",
            asset_type="image",
            path=str(image_path),
            asset_metadata=comic_asset_metadata(
                adaptation_id="adaptation",
                visual_version_id="visual",
                character_id="hero",
                form_key="default",
            ),
        )
    )
    session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id="hero-sheet",
            visual_version_id="visual",
            character_id="hero",
            form_key="default",
            is_recurring=True,
            design_spec_json={"name": "Hero"},
            asset_ids_json={"sheet": "hero-asset"},
            status="approved",
        )
    )
    session.add(
        FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
    )
    session.add(
        FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page",
            panel_no=1,
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
            character_ids_json=["hero"],
            action="主角出现",
            state_snapshot_json={
                "character_contract": {
                    "required_character_ids": ["hero"],
                    "forbidden_character_ids": [],
                    "background_extras": "none",
                    "scene_role": "arrival",
                },
            },
        )
    )
    session.commit()


def test_comic_page_policy_safe_retry_uses_nested_character_contract(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: list[str] = []

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        received.append(prompt)
        if len(received) == 1:
            raise ImageGenerationError('HTTP 400 from image API: {"error":{"code":"content_policy_violation"}}')
        return VALID_LANDSCAPE

    with Session(engine) as session:
        _seed_single_hero_page(session, tmp_path)

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(received) == 2
        assert "- Hero:" in received[0]
        assert "original fictional" in received[1]
        assert "Figure A" in received[1] and "Hero" not in received[1]
        assert "character_reference_assets" not in received[1]


def test_reference_mode_is_reset_when_a_later_attempt_uses_the_reference_sheet(tmp_path, monkeypatch) -> None:
    """A degraded first attempt must not leave its mode on an image the reference request produced."""
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: list[str] = []

    def provider(prompt: str, **kwargs) -> bytes:  # noqa: ANN003
        received.append(prompt)
        if len(received) == 1:
            raise ImageGenerationError('HTTP 400 from image API: {"error":{"code":"content_policy_violation"}}')
        if len(received) == 2:
            raise TimeoutError("image request timed out")
        return VALID_LANDSCAPE

    with Session(engine) as session:
        _seed_single_hero_page(session, tmp_path)
        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(received) == 3
        assert "- Hero:" in received[2] and "Figure A" not in received[2]
        asset = session.query(PicturebookAsset).filter_by(asset_id=result["asset_ids"][0]).one()
        assert asset.asset_metadata["reference_mode"] == "image_text_reference_sheet_v1"
        assert "reference_fallback_reason" not in asset.asset_metadata


def test_comic_page_image_repairs_elder_alias_before_reference_lookup(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: dict[str, list[str] | None] = {}

    def provider(
        prompt: str,
        reference_image_path: str | None = None,
        reference_image_paths: list[str] | None = None,
    ) -> bytes:
        received["reference_image_paths"] = reference_image_paths
        return VALID_LANDSCAPE

    with Session(engine) as session:
        sheet_image = tmp_path / "eldest-brother-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="eldest-brother-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    character_id="char_eldest_brother",
                    form_key="default",
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="eldest-brother-sheet",
                visual_version_id="visual",
                character_id="char_eldest_brother",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Eldest Brother"},
                asset_ids_json={"sheet": "eldest-brother-asset"},
                status="approved",
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame-1",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=[],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[{"character_id": "char_elder_brother", "name": "大哥"}],
                location="宫殿",
                props_json=[],
                visual_action="站立",
                emotional_state="",
                narration="He waits.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={"subtitle_zh": "他在等待。"},
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page",
            panel_no=1,
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
            character_ids_json=["char_elder_brother"],
            action="大哥站立",
            state_snapshot_json={},
        )
        session.add_all([page, panel])
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert panel.character_ids_json == ["char_eldest_brother"]
        assert page.reference_asset_ids_json == ["eldest-brother-asset"]
        assert received["reference_image_paths"] == [str(sheet_image)]


def test_comic_page_image_repairs_role_and_spelling_alias_in_persisted_contract(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: dict[str, list[str] | None] = {}

    def provider(
        prompt: str,
        reference_image_path: str | None = None,
        reference_image_paths: list[str] | None = None,
    ) -> bytes:
        received["reference_image_paths"] = reference_image_paths
        return VALID_LANDSCAPE

    with Session(engine) as session:
        sheet_image = tmp_path / "harun-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={"aspect_ratio": "16:9"},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="harun-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    character_id="harun_al_rashid",
                    form_key="default",
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="harun-sheet",
                visual_version_id="visual",
                character_id="harun_al_rashid",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Harun al-Rashid"},
                asset_ids_json={"sheet": "harun-asset"},
                status="approved",
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame-1",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=[],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[
                    {"character_id": "caliph_haroun_al_raschid", "name": "Caliph Haroun al-Raschid"}
                ],
                location="宫殿",
                props_json=[],
                visual_action="站立",
                emotional_state="",
                narration="He waits.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={"subtitle_zh": "他在等待。"},
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_single_v2",
            status="confirmed",
        )
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page",
            panel_no=1,
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
            character_ids_json=["caliph_haroun_al_raschid"],
            action="哈伦站立",
            state_snapshot_json={
                "character_contract": {
                    "required_character_ids": ["caliph_haroun_al_raschid"],
                    "forbidden_character_ids": [],
                    "required_character_forms": {},
                }
            },
        )
        session.add_all([page, panel])
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert panel.character_ids_json == ["harun_al_rashid"]
        assert page.reference_asset_ids_json == ["harun-asset"]
        assert received["reference_image_paths"] == [str(sheet_image)]


def test_character_contract_rejects_unapproved_planner_extra_instead_of_dropping_it() -> None:
    sheet = FairyTaleCharacterDesignSheet(
        sheet_id="baker-sheet",
        visual_version_id="visual",
        character_id="baker",
        form_key="default",
        design_spec_json={"name": "The Baker"},
        asset_ids_json={"sheet": "baker-asset"},
        status="approved",
    )

    with pytest.raises(ComicImageContractError, match="character_contract_invalid"):
        canonicalize_character_contract(
            {
                "required_character_ids": ["baker", "cookshop_owner"],
                "named_actor_ids": ["baker", "cookshop_owner"],
                "forbidden_character_ids": [],
            },
            [sheet],
        )


def test_transient_source_actor_is_allowed_without_reference_sheet() -> None:
    sheet = FairyTaleCharacterDesignSheet(
        sheet_id="red-cap-sheet",
        visual_version_id="visual",
        character_id="red_cap",
        form_key="default",
        design_spec_json={"name": "Little Red-Cap"},
        asset_ids_json={"sheet": "red-cap-asset"},
        status="approved",
    )

    contract = canonicalize_character_contract(
        {
            "required_character_ids": ["red_cap", "mother"],
            "named_actor_ids": ["red_cap", "mother"],
            "forbidden_character_ids": [],
        },
        [sheet],
        allowed_character_ids={"mother"},
    )

    assert contract["required_character_ids"] == ["red_cap", "mother"]


def test_landscape_quad_repairs_all_four_elder_aliases_before_reference_lookup(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: dict[str, list[str] | None] = {}

    def provider(
        prompt: str,
        reference_image_path: str | None = None,
        reference_image_paths: list[str] | None = None,
    ) -> bytes:
        received["reference_image_paths"] = reference_image_paths
        return VALID_LANDSCAPE

    with Session(engine) as session:
        sheet_image = tmp_path / "eldest-brother-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="童话", target_word=""))
        configure_canvas_profile(session)
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={"aspect_ratio": "16:9"},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="eldest-brother-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    character_id="char_eldest_brother",
                    form_key="default",
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="eldest-brother-sheet",
                visual_version_id="visual",
                character_id="char_eldest_brother",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Eldest Brother"},
                asset_ids_json={"sheet": "eldest-brother-asset"},
                status="approved",
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="d",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in range(1, 5):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id=str(number),
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "char_elder_brother", "name": "大哥"}],
                    location="宫殿",
                    props_json=[],
                    visual_action="站立",
                    emotional_state="",
                    narration="He waits.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": "他在等待。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_quad_v2",
            status="confirmed",
        )
        panels = [
            FairyTaleComicPanel(
                panel_id=f"panel-{number}",
                comic_page_id="page",
                panel_no=number,
                crop_rect_json={"x": 0, "y": 0, "width": 0.5, "height": 0.5},
                character_ids_json=["char_elder_brother"],
                action="大哥站立",
                state_snapshot_json={},
            )
            for number in range(1, 5)
        ]
        session.add_all([page, *panels])
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert [panel.character_ids_json for panel in panels] == [["char_eldest_brother"]] * 4
        assert page.reference_asset_ids_json == ["eldest-brother-asset"]
        assert received["reference_image_paths"] == [str(sheet_image)]


def test_comic_page_image_does_not_reuse_legacy_assets_without_reference_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls = {"count": 0}

    def provider(prompt: str, reference_image_path: str | None = None) -> bytes:
        calls["count"] += 1
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "frog-sheet.png"
        sheet_image.write_bytes(_png())
        legacy_image = tmp_path / "legacy-page.png"
        legacy_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince", form_key="frog"
                ),
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="legacy-page-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(legacy_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    comic_page_id="page",
                    episode_id="episode",
                    quality_status="pending",
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert result["skipped"] == 0
        assert calls["count"] == 1


def test_comic_page_image_falls_back_to_text_prompt_when_reference_mode_is_unsupported(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str | None] = []

    def provider(prompt: str, reference_image_path: str | None = None) -> bytes:
        calls.append(reference_image_path)
        if reference_image_path is not None:
            raise ImageGenerationError(
                'HTTP 400 from image API: {"error":{"message":"Tool choice \'image_generation\' not found in \'tools\' parameter.","param":"tool_choice"}}'
            )
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "frog-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince", form_key="frog"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert calls[0] is not None
        assert calls[1] is None
        asset = (
            session.query(PicturebookAsset).filter_by(asset_type="image").order_by(PicturebookAsset.id.desc()).first()
        )
        assert asset is not None
        assert asset.asset_metadata["reference_mode"] == "textual_reference_fallback_v1"
        assert asset.asset_metadata["reference_fallback_reason"].startswith("HTTP 400 from image API")


def test_comic_page_image_explains_when_reference_and_text_protocols_are_both_unsupported(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str, reference_image_path: str | None = None) -> bytes:
        raise ImageGenerationError(
            'HTTP 400 from image API: {"error":{"message":"Tool choice \'image_generation\' not found in \'tools\' parameter.","param":"tool_choice"}}'
        )

    with Session(engine) as session:
        sheet_image = tmp_path / "frog-sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert "参考图模式和纯文生图模式均不可用" in result["failed_page_details"][0]["error"]
        assert "当前图片供应商网关不支持 gpt-image-2 图片协议" in result["failed_page_details"][0]["error"]


def test_comic_page_image_requires_missing_character_reference_assets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="青蛙说话",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=lambda prompt: _png(),
        )

        assert result["generated"] == 0
        assert result["failed_page_details"][0]["code"] == "missing_reference_sheet"
        assert "缺少角色参考设定图" in result["failed_page_details"][0]["error"]


def test_character_reference_lookup_prefers_default_when_other_forms_exist(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        visual = FairyTaleVisualVersion(
            visual_version_id="visual",
            project_id="project",
            adaptation_id="adaptation",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={},
        )
        session.add_all(
            [
                PicturebookProject(project_id="project", title="奥德赛", target_word=""),
                visual,
                FairyTaleCharacterDesignSheet(
                    sheet_id="default-sheet",
                    visual_version_id="visual",
                    character_id="odysseus",
                    form_key="default",
                    is_recurring=True,
                    design_spec_json={},
                    asset_ids_json={"sheet": "default-asset"},
                    status="approved",
                ),
                FairyTaleCharacterDesignSheet(
                    sheet_id="sailor-sheet",
                    visual_version_id="visual",
                    character_id="odysseus",
                    form_key="sailor",
                    is_recurring=True,
                    design_spec_json={},
                    asset_ids_json={"sheet": "sailor-asset"},
                    status="approved",
                ),
                PicturebookAsset(
                    asset_id="default-asset",
                    project_id="project",
                    asset_type="image",
                    path="default.png",
                    mime_type="image/png",
                ),
                PicturebookAsset(
                    asset_id="sailor-asset",
                    project_id="project",
                    asset_type="image",
                    path="sailor.png",
                    mime_type="image/png",
                ),
            ]
        )
        session.flush()

        references, missing = _character_reference_assets(
            session, project_id="project", visual=visual, needed={"odysseus"}
        )

        assert missing == []
        assert [item["asset_id"] for item in references] == ["default-asset"]


def test_comic_page_image_blocks_unknown_panel_character_before_provider_request(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []
    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="小红帽", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="little_red_cap",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "Little Red-Cap"},
                asset_ids_json={},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["red_cap"],
                action="小红帽出发",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=lambda prompt: calls.append(prompt) or _png(),
        )

        assert result["generated"] == 0
        assert result["failed_page_details"][0]["code"] == "character_contract_invalid"
        assert calls == []


def test_comic_page_image_allows_pages_without_characters(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    received: list[str] = []

    def provider(prompt: str) -> bytes:
        received.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=[],
                action="空旷的宫殿走廊",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(received) == 1
        assert "Cast (" not in received[0]
        assert "No named character appears in this panel" in received[0]


def test_comic_page_image_failure_details_include_page_number_and_error(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        if "动作 2" in prompt:
            raise RuntimeError("provider timeout")
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        for number in (1, 2):
            session.add(
                FairyTaleComicPage(
                    comic_page_id=f"page-{number}",
                    episode_id="episode",
                    visual_version_id="visual",
                    page_no=number,
                    layout_template="stacked_double",
                    status="confirmed",
                )
            )
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"panel-{number}",
                    comic_page_id=f"page-{number}",
                    panel_no=1,
                    crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                    character_ids_json=["frog_prince"],
                    action=f"动作 {number}",
                    state_snapshot_json={},
                )
            )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert result["failed_pages"] == [2]
        assert result["failed_page_details"] == [
            {
                "comic_page_id": "page-2",
                "page_no": 2,
                "code": "image_provider_error",
                "error": "provider timeout",
            }
        ]


def test_provider_failure_redacts_bearer_api_key_token_and_secret_values(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    literal_secrets = ("bearer-value", "api-value", "token-value", "secret-value")

    def provider(prompt: str) -> bytes:
        raise RuntimeError("Bearer bearer-value api_key=api-value token:token-value secret secret-value")

    with Session(engine) as session:
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
        session.add(page)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="动作",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        persisted = str(page.visual_audit_json)
        displayed = str(result["failed_page_details"])
        for secret in literal_secrets:
            assert secret not in persisted
            assert secret not in displayed
        assert "[redacted]" in persisted
        assert "[redacted]" in displayed


def test_comic_page_image_retries_retryable_network_errors(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls = {"count": 0}

    def provider(prompt: str) -> bytes:
        calls["count"] += 1
        if calls["count"] == 1:
            raise urllib.error.URLError("SSL: UNEXPECTED_EOF_WHILE_READING")
        return _png()

    with Session(engine) as session:
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page-1",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page-1",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="动作 1",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert result["failed_pages"] == []
        assert calls["count"] == 2


def test_comic_page_image_explains_unsupported_image_tool_choice(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        raise ImageGenerationError(
            'HTTP 400 from image API: {"error":{"message":"Tool choice \'image_generation\' not found in \'tools\' parameter.","param":"tool_choice"}}'
        )

    with Session(engine) as session:
        sheet_image = tmp_path / "sheet.png"
        sheet_image.write_bytes(_png())
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="sheet-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", character_id="frog_prince"
                ),
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="sheet",
                visual_version_id="visual",
                character_id="frog_prince",
                form_key="frog",
                is_recurring=True,
                design_spec_json={"name": "青蛙"},
                asset_ids_json={"sheet": "sheet-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page-1",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page-1",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=["frog_prince"],
                action="动作 1",
                state_snapshot_json={},
            )
        )
        session.commit()

        result = generate_comic_page_images(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 0
        assert "图片模型接口不支持当前图片生成请求" in result["failed_page_details"][0]["error"]


def test_legacy_empty_contract_recovers_structured_storyboard_characters(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="皇帝的新装", target_word=""))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="emperor-sheet",
                visual_version_id="visual",
                character_id="emperor",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "The Emperor"},
                asset_ids_json={"sheet": "emperor-asset"},
                status="approved",
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="tricksters-sheet",
                visual_version_id="visual",
                character_id="tricksters",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "The Two Tricksters"},
                asset_ids_json={"sheet": "tricksters-asset"},
                status="approved",
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame-1",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=[],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[
                    {"character_id": "char_emperor", "name": "皇帝"},
                    {"character_id": "char_weavers", "name": "两个骗子织工"},
                ],
                location="palace",
                props_json=[],
                visual_action="The Emperor listens.",
                emotional_state="",
                narration="He listens.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={
                    "character_contract": {"required_character_ids": [], "forbidden_character_ids": []},
                    "subtitle_zh": "他在听。",
                },
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_single_v2",
            status="confirmed",
        )
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page",
            panel_no=1,
            crop_rect_json={},
            character_ids_json=[],
            action="The Emperor listens.",
            state_snapshot_json={
                "character_contract": {"required_character_ids": [], "forbidden_character_ids": []},
            },
        )
        session.add_all([page, panel])
        session.commit()

        assert normalize_comic_page_character_ids(session, page) == 1
        assert panel.character_ids_json == ["emperor", "tricksters"]
        assert resolve_page_character_contract(session, page)["reference_character_ids"] == ["emperor", "tricksters"]


def test_page_prompt_carries_persistent_undressed_state_from_previous_page(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="皇帝的新装", target_word=""))
        visual = FairyTaleVisualVersion(
            visual_version_id="visual",
            project_id="project",
            adaptation_id="adaptation",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={},
        )
        session.add(visual)
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="emperor-sheet",
                visual_version_id="visual",
                character_id="emperor",
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": "The Emperor"},
                asset_ids_json={"sheet": "emperor-asset"},
                status="approved",
            )
        )
        sheet_image = tmp_path / "emperor.png"
        sheet_image.write_bytes(_png())
        session.add(
            PicturebookAsset(
                asset_id="emperor-asset",
                project_id="project",
                asset_type="image",
                path=str(sheet_image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    character_id="emperor",
                    form_key="default",
                ),
            )
        )
        first = FairyTaleComicPage(
            comic_page_id="page-6",
            episode_id="episode",
            visual_version_id="visual",
            page_no=6,
            layout_template="landscape_single_v2",
            status="confirmed",
        )
        session.add(first)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-6",
                comic_page_id="page-6",
                panel_no=1,
                crop_rect_json={},
                character_ids_json=["emperor"],
                action="The Emperor removes his real clothes and places them on a stool.",
                state_snapshot_json={
                    "character_contract": {"required_character_ids": ["emperor"], "forbidden_character_ids": []}
                },
            )
        )
        current = FairyTaleComicPage(
            comic_page_id="page-7",
            episode_id="episode",
            visual_version_id="visual",
            page_no=7,
            layout_template="landscape_single_v2",
            status="confirmed",
        )
        session.add(current)
        session.add(
            FairyTaleComicPanel(
                panel_id="panel-7",
                comic_page_id="page-7",
                panel_no=1,
                crop_rect_json={},
                character_ids_json=["emperor"],
                action="The Emperor continues the parade.",
                state_snapshot_json={
                    "character_contract": {"required_character_ids": ["emperor"], "forbidden_character_ids": []}
                },
            )
        )
        session.commit()

        prompt, _ = _prompt(session, current, visual, project_id="project")
        assert "Continuity (overrides the reference sheet):" in prompt
        assert "costume: underwear only" in prompt
        assert "do not restore the default royal robe" in prompt
