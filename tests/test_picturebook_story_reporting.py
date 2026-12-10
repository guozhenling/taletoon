from io import BytesIO
import json
from pathlib import Path
import wave
from zipfile import ZipFile

from PIL import Image

from taletoon.db.repositories import create_local_video_analysis_run, update_local_video_analysis_run
from taletoon.db.session import session_scope
from taletoon.picturebook.image_pipeline import generate_picturebook_images
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.reporting import write_picturebook_outputs
from taletoon.picturebook.repositories import create_picturebook_project, replace_picturebook_pages
from taletoon.picturebook.schemas import AudioBytesResult, PicturebookCreateRequest, PicturebookPlanRequest
from taletoon.picturebook.source_adapters import load_local_video_templates
from taletoon.picturebook.story_aggregator import aggregate_story_sources
from taletoon.picturebook.tts_client import generate_picturebook_tts
from taletoon.picturebook.video_composer import compose_picturebook_video


def _png_bytes(size: tuple[int, int] = (720, 1280)) -> bytes:
    image = Image.new("RGB", size, color=(240, 245, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(duration_ms: int = 1800, sample_rate: int = 8000, sample_value: int = 800) -> bytes:
    buffer = BytesIO()
    frames = int(sample_rate * duration_ms / 1000)
    frame = int(sample_value).to_bytes(2, byteorder="little", signed=True)
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(frame * frames)
    return buffer.getvalue()


def _create_local_video_run(
    session,
    *,
    run_id: str,
    title: str,
    report_path: str,
    summary_json: dict | None = None,
    storyboard_json: dict | None = None,
    visual_style_json: dict | None = None,
    audio_style_json: dict | None = None,
    generation_assets_json: dict | None = None,
) -> None:
    create_local_video_analysis_run(
        session,
        run_id=run_id,
        source_platform="douyin",
        source_title=title,
        source_note=None,
        tags=[],
        original_filename=f"{run_id}.mp4",
        mime_type="video/mp4",
        file_size_bytes=1024,
        base64_size_bytes=1368,
        local_video_path=None,
        retain_video=False,
        model_provider="mimo",
        model_name="mimo-v2.5",
        fps=2.0,
        media_resolution="default",
        analysis_mode="full",
    )
    update_local_video_analysis_run(
        session,
        run_id,
        analysis_status="success",
        parse_status="structured",
        summary_json=summary_json or {},
        storyboard_json=storyboard_json or {},
        visual_style_json=visual_style_json or {},
        audio_style_json=audio_style_json or {},
        generation_assets_json=generation_assets_json or {},
        report_path=report_path,
    )


def _write_fake_video(cmd: list[str]) -> None:
    output = Path(cmd[-1])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"fake mp4")


def _create_story_project(session, tmp_path: Path) -> str:
    _create_local_video_run(
        session,
        run_id="run-a",
        title="Warm Garden Story",
        report_path="/reports/warm-garden.md",
        summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
        storyboard_json={"shots": [{"summary": "森林入口"}]},
        visual_style_json={"style_summary": "warm watercolor storybook", "palette": "sunny yellow"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={
            "character_prompt": "Original rabbit explorer.",
            "video_generation_prompt": "Original forest adventure short.",
            "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
        },
    )
    _create_local_video_run(
        session,
        run_id="run-b",
        title="Soft Hill Story",
        report_path="/reports/soft-hill.md",
        summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
        storyboard_json={"shots": [{"summary": "山坡远景"}]},
        visual_style_json={"style_summary": "warm watercolor storybook", "palette": "leaf green"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={
            "character_prompt": "Original squirrel guide.",
            "video_generation_prompt": "Original hilltop learning short.",
            "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
        },
    )
    source_reports = load_local_video_templates(session, ["run-a", "run-b"])
    aggregated = aggregate_story_sources(source_reports, primary_source_id="run-a")

    project = create_picturebook_project(
        session,
        PicturebookCreateRequest(
            title="小熊找苹果",
            target_word="brave",
            target_word_cn="勇敢",
            generation_mode="story_narrative_v1",
            template_id="story_narrative_v1",
            source_local_video_run_ids=["run-a", "run-b"],
            primary_source_local_video_run_id="run-a",
            primary_learning_word="brave",
            target_vocabulary=["bear", "apple", "garden"],
            topic_name="小熊找苹果",
            topic_brief="小熊在花园里寻找苹果并学会分享。",
            target_duration_seconds=24,
            page_count=4,
            subtitle_style={"mode": "storybook_yellow_top_v1"},
        ),
    )
    plan = build_picturebook_plan(
        PicturebookPlanRequest(
            target_word="brave",
            target_word_cn="勇敢",
            generation_mode="story_narrative_v1",
            template_id="story_narrative_v1",
            source_local_video_run_ids=["run-a", "run-b"],
            primary_source_local_video_run_id="run-a",
            primary_learning_word="brave",
            target_vocabulary=["bear", "apple", "garden"],
            topic_name="小熊找苹果",
            topic_brief="小熊在花园里寻找苹果并学会分享。",
            target_duration_seconds=24,
            page_count=4,
            subtitle_style={"mode": "storybook_yellow_top_v1"},
        ),
        source_asset=aggregated,
    )
    project.character_bible = plan.character_bible
    project.style_bible = plan.style_bible
    project.safety_rules = plan.safety_rules
    project.story_brief = {
        "topic_name": "小熊找苹果",
        "topic_brief": "小熊在花园里寻找苹果并学会分享。",
        "primary_learning_word": "brave",
        "target_vocabulary": ["bear", "apple", "garden"],
        "target_duration_seconds": 24,
    }
    project.continuity_bible = {
        "generation_mode": "story_narrative_v1",
        "page_count": len(plan.pages),
        "source_report_ids": ["run-a", "run-b"],
        "aggregated": aggregated,
        "continuity_rules": plan.pages[0].data.get("continuity_constraints", []),
    }
    project.settings = {
        **(project.settings or {}),
        "bgm_prompt": plan.bgm_prompt,
        "voice_prompt": plan.voice_prompt,
        "negative_prompt": plan.negative_prompt,
        "subtitle_style": {"mode": "storybook_yellow_top_v1"},
    }
    replace_picturebook_pages(session, project, plan.pages)
    project_id = project.project_id

    generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())
    generate_picturebook_tts(
        session,
        project_id=project_id,
        provider=lambda _text, _voice, _speed, narration_prompt=None: AudioBytesResult(
            audio_bytes=_wav_bytes(),
            duration_ms=1800,
            mime_type="audio/wav",
            extension=".wav",
        ),
    )
    compose_picturebook_video(session, project_id=project_id, ffmpeg_runner=_write_fake_video)
    return project_id


def test_story_reporting_outputs_auditable_report_and_reproducible_manifest(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_story_project(session, tmp_path)
        outputs = write_picturebook_outputs(session, project_id=project_id)

    report_path = Path(outputs["audit_report_path"])
    manifest_path = Path(outputs["audit_manifest_path"])
    bundle_path = Path(outputs["audit_asset_bundle_path"])
    report = report_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert report_path.name == "绘本生成报告.md"
    assert manifest_path.name == "绘本复刻清单.json"
    assert bundle_path.name == "绘本资产包.zip"
    assert (tmp_path / "outputs" / "picturebooks" / project_id / "reports" / "picturebook-report.md").exists()
    assert (tmp_path / "outputs" / "picturebooks" / project_id / "manifest.json").exists()
    assert (tmp_path / "outputs" / "picturebooks" / project_id / "picturebook-assets.zip").exists()

    assert "## 项目概览" in report
    assert "生成模式：story_narrative_v1" in report
    assert "## 主题 / 故事 Brief" in report
    assert "小熊在花园里寻找苹果并学会分享。" in report
    assert "## 来源报告与聚合摘要" in report
    assert "Warm Garden Story" in report
    assert "Soft Hill Story" in report
    assert "问题开场 -> 冒险 -> 收尾" in report
    assert "## 连续性规则" in report
    assert "same little bear with a red scarf" in report
    assert "## 每页脚本与生成 Prompt" in report
    assert "镜头动作" in report
    assert "图片 Prompt Sections" in report
    assert "配音 Prompt" in report
    assert "## 质量检查" in report
    assert "## 资产清单" in report
    assert "## 输出结果" in report
    assert "final.mp4" in report
    assert "## 角色一致性 Bible" in report
    assert "## 视觉风格与音频策略" in report
    assert "## 分页脚本与生成 Prompt" in report

    assert manifest["manifest_version"] == "picturebook_story_v2"
    assert manifest["project"]["generation_mode"] == "story_narrative_v1"
    assert manifest["project"]["story_brief"]["topic_name"] == "小熊找苹果"
    assert manifest["project"]["continuity_bible"]["generation_mode"] == "story_narrative_v1"
    assert manifest["sources"]["reports"][0]["title"] == "Warm Garden Story"
    assert manifest["sources"]["aggregated"]["story_patterns"]["core_template"] == "问题开场 -> 冒险 -> 收尾"
    assert outputs["report_path"].endswith("picturebook-report.md")
    assert outputs["manifest_path"].endswith("manifest.json")
    assert outputs["asset_bundle_path"].endswith("picturebook-assets.zip")
    assert manifest["outputs"]["report_path"].endswith("绘本生成报告.md")
    assert manifest["outputs"]["manifest_path"].endswith("绘本复刻清单.json")
    assert manifest["outputs"]["asset_bundle_path"].endswith("绘本资产包.zip")
    assert manifest["outputs"]["video_path"].endswith("final.mp4")
    with ZipFile(bundle_path) as bundle:
        bundled_manifest = json.loads(bundle.read("绘本复刻清单.json"))
    assert bundled_manifest["outputs"]["video_path"].endswith("final.mp4")

    first_page = manifest["pages"][0]
    assert (
        first_page["voice_prompt"] == "gentle original narrator voice, warm preschool pacing, clear English repetition"
    )
    assert first_page["prompt_sections"]["style"]["art_direction"]
    assert first_page["quality_checks"]["script"] == []
    assert first_page["linked_assets"]["image_with_text"]["path"].endswith(".png")
    assert first_page["linked_assets"]["audio"]["metadata"]["voice_prompt"]


def test_story_reporting_keeps_legacy_bundle_builder_default_name(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_story_project(session, tmp_path)
        outputs = write_picturebook_outputs(session, project_id=project_id)

    assert outputs["asset_bundle_path"].endswith("picturebook-assets.zip")
    assert outputs["audit_asset_bundle_path"].endswith("绘本资产包.zip")
    assert (tmp_path / "outputs" / "picturebooks" / project_id / "picturebook-assets.zip").exists()
