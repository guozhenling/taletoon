from io import BytesIO

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import FairyTaleCharacterDesignSheet, PicturebookAsset, PicturebookProject
from taletoon.image_generation.client import ImageGenerationError
from taletoon.picturebook.character_design_service import (
    CHARACTER_DESIGN_SHEET_SIZE,
    generate_character_design_sheets,
    normalize_character_design_sheet,
)
from taletoon.picturebook.comic_panel_service import approve_visual_version, create_visual_version


def _png(size: tuple[int, int] = (900, 1600)) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "white").save(output, format="PNG")
    return output.getvalue()


def test_character_design_sheet_normalization_uses_landscape_canvas_without_cropping() -> None:
    image = normalize_character_design_sheet(_png((900, 1600)))

    with Image.open(BytesIO(image)) as rendered:
        assert rendered.size == CHARACTER_DESIGN_SHEET_SIZE
        assert rendered.width > rendered.height


def test_generates_single_three_view_sheet_before_visual_version_approval() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "frog_prince", "name": "青蛙王子", "role": "主角"}],
            style_preset="european_fairy_tale_comic_v1",
        )
        result = generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            provider=provider,
        )
        sheets = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
        )

        assert result["generated"] == 2
        assert len(calls) == 2
        assert {sheet.form_key for sheet in sheets} == {"frog", "prince"}
        assert all(set(sheet.asset_ids_json) == {"sheet"} for sheet in sheets)
        assert all("front, side and back views" in prompt for prompt in calls)
        assert all("16:9 turnaround sheet" in prompt for prompt in calls)
        assets = session.query(PicturebookAsset).filter_by(asset_type="image").all()
        assert len(assets) == 2
        for asset in assets:
            with Image.open(asset.path) as image:
                assert image.size == CHARACTER_DESIGN_SHEET_SIZE

        approved = approve_visual_version(session, version.visual_version_id)

        assert approved.status == "approved"


def test_character_design_generation_uses_autonomous_visual_directions() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="三只小猪", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "pig_one", "name": "第一只小猪", "role": "主角"}],
            style_preset="storybook_comic_v1",
            visual_style="watercolor paper texture",
            character_visual_direction="small blue overalls and round silhouettes",
            reference_report_id="report-17",
        )
        generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            provider=provider,
        )

        sheet = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).one()
        )
        assert version.design_spec_json["visual_style"] == "watercolor paper texture"
        assert version.design_spec_json["reference_report_id"] == "report-17"
        assert sheet.design_spec_json["character_visual_direction"] == "small blue overalls and round silhouettes"
        assert all("watercolor paper texture" in prompt for prompt in calls)
        assert all("small blue overalls and round silhouettes" in prompt for prompt in calls)
        # The report id is provenance metadata, not something to show the image model.
        assert sheet.design_spec_json["reference_report_id"] == "report-17"
        assert not any("report-17" in prompt for prompt in calls)


def test_retries_only_selected_character_design_sheet() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="三只小猪", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[
                {"character_id": "pig_one", "name": "第一只小猪", "role": "主角"},
                {"character_id": "pig_two", "name": "第二只小猪", "role": "主角"},
            ],
            style_preset="storybook_comic_v1",
        )
        generate_character_design_sheets(
            session, project_id="project", visual_version_id=version.visual_version_id, provider=provider
        )
        calls.clear()

        result = generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            character_ids=["pig_two"],
            regenerate=True,
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(calls) == 1
        assert all("Pig Two" in prompt for prompt in calls)  # English prompt name for a Chinese display name


def test_retries_only_selected_character_design_sheet_id() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        return _png()

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "frog_prince", "name": "青蛙王子", "role": "主角"}],
            style_preset="storybook_comic_v1",
        )
        generate_character_design_sheets(
            session, project_id="project", visual_version_id=version.visual_version_id, provider=provider
        )
        sheets = (
            session.query(FairyTaleCharacterDesignSheet)
            .filter_by(
                visual_version_id=version.visual_version_id,
                character_id="frog_prince",
            )
            .order_by(FairyTaleCharacterDesignSheet.form_key)
            .all()
        )
        calls.clear()

        result = generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            sheet_ids=[sheets[0].sheet_id],
            regenerate=True,
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(calls) == 1
        assert f"Form: {sheets[0].form_key} " in calls[0]
        assert f"Form: {sheets[1].form_key} " not in calls[0]


def test_character_design_generation_records_provider_failure_details() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def provider(prompt: str) -> bytes:
        raise TimeoutError("image provider timed out")

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "frog_prince", "name": "青蛙王子", "role": "主角"}],
            style_preset="european_fairy_tale_comic_v1",
        )

        result = generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            regenerate=True,
            provider=provider,
        )

        assert result["generated"] == 0
        assert len(result["failed_sheets"]) == 2
        assert len(result["failed_sheet_details"]) == 2
        assert {item["error_type"] for item in result["failed_sheet_details"]} == {"TimeoutError"}
        assert all("image provider timed out" in item["error_detail"] for item in result["failed_sheet_details"])


def test_content_policy_violation_retries_with_original_generic_prompt() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(prompt: str) -> bytes:
        calls.append(prompt)
        if len(calls) == 1:
            raise ImageGenerationError('HTTP 400 from image API: {"error":{"code":"content_policy_violation"}}')
        return _png()

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="阿拉丁与神灯",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "aladdin", "name": "Aladdin", "role": "young protagonist"}],
            style_preset="european_fairy_tale_comic_v1",
        )

        result = generate_character_design_sheets(
            session,
            project_id="project",
            visual_version_id=version.visual_version_id,
            provider=provider,
        )

        assert result["generated"] == 1
        assert len(calls) == 2
        assert "Aladdin" in calls[0]
        assert "Aladdin" not in calls[1]
        assert "existing copyrighted" in calls[1]
