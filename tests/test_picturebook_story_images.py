from io import BytesIO
import json
from pathlib import Path

from PIL import Image

from taletoon.db.session import session_scope
from taletoon.picturebook.image_pipeline import generate_picturebook_images
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.prompt_builder import build_picturebook_image_prompt
from taletoon.picturebook.reporting import write_picturebook_outputs
from taletoon.picturebook.repositories import (
    create_picturebook_project,
    get_picturebook_project,
    list_picturebook_assets,
    list_picturebook_pages,
    replace_picturebook_pages,
)
from taletoon.picturebook.schemas import PicturebookCreateRequest, PicturebookPlanRequest
from taletoon.picturebook.text_overlay import overlay_picturebook_subtitle


def _png_bytes(size: tuple[int, int]) -> bytes:
    image = Image.new("RGB", size, color=(248, 214, 120))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _create_story_project(session) -> str:
    request = PicturebookCreateRequest(
        title="小熊找苹果",
        target_word="brave",
        target_word_cn="勇敢",
        generation_mode="story_narrative_v1",
        template_id="story_narrative_v1",
        primary_learning_word="brave",
        target_vocabulary=["bear", "apple", "garden"],
        topic_name="小熊找苹果",
        topic_brief="小熊在花园里寻找苹果并学会分享。",
        page_count=4,
        subtitle_style={"mode": "storybook_yellow_top_v1"},
    )
    project = create_picturebook_project(session, request)
    plan = build_picturebook_plan(
        PicturebookPlanRequest(
            target_word="brave",
            target_word_cn="勇敢",
            generation_mode="story_narrative_v1",
            template_id="story_narrative_v1",
            primary_learning_word="brave",
            target_vocabulary=["bear", "apple", "garden"],
            topic_name="小熊找苹果",
            topic_brief="小熊在花园里寻找苹果并学会分享。",
            page_count=4,
            subtitle_style={"mode": "storybook_yellow_top_v1"},
        )
    )
    project.character_bible = plan.character_bible
    project.style_bible = {
        **(plan.style_bible or {}),
        "subtitle_style": {"mode": "storybook_yellow_top_v1"},
    }
    replace_picturebook_pages(session, project, plan.pages)
    return project.project_id


def test_story_image_pipeline_preserves_raw_asset_and_normalizes_story_output(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_story_project(session)
        page_count = len(list_picturebook_pages(session, project_id))

        summary = generate_picturebook_images(
            session,
            project_id=project_id,
            provider=lambda _prompt: _png_bytes((832, 1216)),
        )
        assets = list_picturebook_assets(session, project_id)
        raw_asset = next(asset for asset in assets if asset.asset_type == "image")
        text_asset = next(asset for asset in assets if asset.asset_type == "image_with_text")
        raw_image = Image.open(raw_asset.path)
        text_image = Image.open(text_asset.path)
        raw_asset_id = raw_asset.asset_id
        raw_metadata = dict(raw_asset.asset_metadata or {})
        text_metadata = dict(text_asset.asset_metadata or {})

    assert summary.generated == page_count
    assert raw_image.size == (832, 1216)
    assert text_image.size == (1080, 1920)
    assert raw_metadata["image_size"] == {"width": 832, "height": 1216}
    assert raw_metadata["provider_prompt_version"] == "picturebook_gpt_image_2_v1"
    assert raw_metadata["generation_mode"] == "story_narrative_v1"
    assert raw_metadata["reference_report_ids"] == []
    assert raw_metadata["continuity_checks"]["status"] == "not_run"
    assert text_metadata["raw_asset_id"] == raw_asset_id
    assert text_metadata["source_image_size"] == {"width": 832, "height": 1216}
    assert text_metadata["image_size"] == {"width": 1080, "height": 1920}
    assert text_metadata["provider_prompt_version"] == "picturebook_gpt_image_2_v1"
    assert text_metadata["generation_mode"] == "story_narrative_v1"
    assert text_metadata["continuity_checks"]["status"] == "not_run"
    assert text_metadata["subtitle_style"]["mode"] == "storybook_yellow_top_v1"


def test_story_prompt_and_manifest_capture_storybook_subtitle_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_story_project(session)
        project = get_picturebook_project(session, project_id)
        first_page = list_picturebook_pages(session, project_id)[0]

        prompt = build_picturebook_image_prompt(project, first_page)
        generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes((720, 720)))
        outputs = write_picturebook_outputs(session, project_id=project_id)

    manifest = json.loads(Path(outputs["manifest_path"]).read_text(encoding="utf-8"))
    image_asset = next(asset for asset in manifest["assets"] if asset["type"] == "image")
    text_asset = next(asset for asset in manifest["assets"] if asset["type"] == "image_with_text")
    page = manifest["pages"][0]

    assert "top subtitle safe area" in prompt.provider_prompt
    assert "bottom area reserved for application subtitle overlay" not in prompt.provider_prompt
    assert manifest["project"]["subtitle_style"]["mode"] == "storybook_yellow_top_v1"
    assert page["subtitle_style"]["mode"] == "storybook_yellow_top_v1"
    assert text_asset["metadata"]["raw_asset_id"] == image_asset["asset_id"]
    assert image_asset["metadata"]["image_size"] == {"width": 720, "height": 720}
    assert text_asset["metadata"]["image_size"] == {"width": 1080, "height": 1920}
    assert page["provider_prompt_version"] == "picturebook_gpt_image_2_v1"


def test_storybook_yellow_top_overlay_draws_text_in_top_safe_area() -> None:
    before = Image.open(BytesIO(_png_bytes((1080, 1920)))).convert("RGB")
    after = Image.open(
        BytesIO(
            overlay_picturebook_subtitle(
                _png_bytes((1080, 1920)),
                english="Bear is brave again.",
                chinese="小熊又勇敢起来了。",
                style={"mode": "storybook_yellow_top_v1"},
            )
        )
    ).convert("RGB")

    top_before = before.crop((40, 40, 900, 520))
    top_after = after.crop((40, 40, 900, 520))
    bottom_before = before.crop((40, 1560, 900, 1880))
    bottom_after = after.crop((40, 1560, 900, 1880))
    top_before_bytes = top_before.tobytes()
    top_after_bytes = top_after.tobytes()
    bottom_before_bytes = bottom_before.tobytes()
    bottom_after_bytes = bottom_after.tobytes()
    top_changed = sum(1 for a, b in zip(top_before_bytes, top_after_bytes, strict=False) if a != b)
    bottom_changed = sum(1 for a, b in zip(bottom_before_bytes, bottom_after_bytes, strict=False) if a != b)

    assert top_changed > 1000
    assert bottom_changed < top_changed // 5


def test_normalize_picturebook_frame_crops_to_vertical_canvas_without_white_bars() -> None:
    from taletoon.picturebook.image_pipeline import normalize_picturebook_frame

    normalized = Image.open(BytesIO(normalize_picturebook_frame(_png_bytes((720, 720))))).convert("RGB")

    assert normalized.size == (1080, 1920)
    assert normalized.getpixel((0, 0)) == (248, 214, 120)
