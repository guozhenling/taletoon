import json
from pathlib import Path

from taletoon.db.session import session_scope
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.reporting import write_picturebook_outputs
from taletoon.picturebook.repositories import create_picturebook_project, replace_picturebook_pages
from taletoon.picturebook.schemas import PicturebookCreateRequest, PicturebookPlanRequest
from taletoon.picturebook.storage import build_asset_bundle, get_project_dir, write_manifest, write_project_file


def test_picturebook_storage_writes_manifest_and_zip(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    project_dir = get_project_dir("pb_test")
    stored = write_project_file("pb_test", "images/page-01.png", b"image")
    manifest = write_manifest("pb_test", {"ok": True})
    bundle = build_asset_bundle("pb_test")

    assert project_dir.name == "pb_test"
    assert stored.path.exists()
    assert manifest.path.exists()
    assert bundle.exists()
    assert bundle.name == "picturebook-assets.zip"


def test_picturebook_outputs_include_provider_prompt(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project = create_picturebook_project(
            session,
            PicturebookCreateRequest(
                title="土豆绘本",
                target_word="potato",
                target_word_cn="土豆",
                page_count=5,
                template_id="crayon_object_learning_v1",
                subtitle_style={"mode": "bilingual_integrated", "position": "top_left"},
            ),
        )
        plan = build_picturebook_plan(
            PicturebookPlanRequest(
                target_word="potato",
                target_word_cn="土豆",
                page_count=5,
                template_id="crayon_object_learning_v1",
                subtitle_style={"mode": "bilingual_integrated", "position": "top_left"},
            )
        )
        project.character_bible = plan.character_bible
        project.style_bible = plan.style_bible
        project.settings = {"bgm_prompt": plan.bgm_prompt, "voice_prompt": plan.voice_prompt}
        replace_picturebook_pages(session, project, plan.pages)
        project_id = project.project_id

        outputs = write_picturebook_outputs(session, project_id=project_id)

    manifest = json.loads(Path(outputs["manifest_path"]).read_text(encoding="utf-8"))
    page = manifest["pages"][0]
    assert "provider_prompt" in page
    assert "prompt_sections" in page
    assert manifest["project"]["template_id"] == "crayon_object_learning_v1"
    assert manifest["project"]["subtitle_style"]["mode"] == "bilingual_integrated"
    assert page["subtitle_style"]["position"] == "top_left"
    assert "english_quality_checks" in page
    assert '"type": "Toddler English picturebook page"' in page["provider_prompt"]
    report = Path(outputs["report_path"]).read_text(encoding="utf-8")
    assert "```json" in report
    assert '"text_policy"' in report
    assert "视觉风格与音频策略" in report
    assert "脚本质量检查" in report
    assert f"outputs/picturebooks/{project_id}" in report
