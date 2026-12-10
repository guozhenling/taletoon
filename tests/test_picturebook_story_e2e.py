from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import wave
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.api.workbench_routes import router as workbench_router
from taletoon.db.repositories import create_local_video_analysis_run, update_local_video_analysis_run
from taletoon.db.session import session_scope
from taletoon.workbench.runner import WorkbenchTaskRunner


def _configure_env(monkeypatch, tmp_path: Path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'picturebook-e2e.db'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(picturebook_router)
    app.include_router(workbench_router)
    return TestClient(app)


def _png_bytes(size: tuple[int, int] = (720, 1280), color: tuple[int, int, int] = (240, 245, 255)) -> bytes:
    image = Image.new("RGB", size, color=color)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(duration_ms: int = 1700, sample_rate: int = 8000, sample_value: int = 800) -> bytes:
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
    database_url: str,
    *,
    run_id: str,
    title: str,
    analysis_status: str = "success",
    parse_status: str = "structured",
    summary_json: dict | None = None,
    storyboard_json: dict | None = None,
    visual_style_json: dict | None = None,
    audio_style_json: dict | None = None,
    generation_assets_json: dict | None = None,
    report_path: str | None = None,
    error_message: str | None = None,
) -> None:
    with session_scope(database_url) as session:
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
            analysis_status=analysis_status,
            parse_status=parse_status,
            summary_json=summary_json or {},
            storyboard_json=storyboard_json or {},
            visual_style_json=visual_style_json or {},
            audio_style_json=audio_style_json or {},
            generation_assets_json=generation_assets_json or {},
            report_path=report_path,
            error_message=error_message,
        )


def _install_stub_generation(monkeypatch) -> None:
    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )
    quality_report = {
        "project_id": "",
        "continuity_issues": [],
        "script_issues": [],
        "prompt_issues": [],
        "has_blocking_issues": False,
    }

    def stub_quality(_session, project_id: str):
        return {**quality_report, "project_id": project_id}

    monkeypatch.setattr("taletoon.api.picturebook_routes.run_project_quality_checks", stub_quality)
    monkeypatch.setattr("taletoon.picturebook.reporting.run_project_quality_checks", stub_quality)
    monkeypatch.setattr("taletoon.picturebook.story_tasks.quality.run_project_quality_checks", stub_quality)
    monkeypatch.setattr(
        "taletoon.picturebook.image_pipeline._default_image_provider",
        lambda _prompt: _png_bytes(),
    )

    def stub_tts(_text: str, _voice: str, _speed: float, _narration_prompt: str | None = None):
        from taletoon.picturebook.schemas import AudioBytesResult

        return AudioBytesResult(
            audio_bytes=_wav_bytes(),
            duration_ms=1700,
            mime_type="audio/wav",
            extension=".wav",
        )

    monkeypatch.setattr("taletoon.picturebook.tts_client._default_tts_provider", stub_tts)

    def fake_ffmpeg(cmd: list[str]) -> None:
        output = Path(cmd[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"fake mp4")

    monkeypatch.setattr("taletoon.picturebook.video_composer._run_ffmpeg", fake_ffmpeg)


def _submit_and_wait(runner: WorkbenchTaskRunner, client: TestClient, path: str, payload: dict) -> dict:
    submitted = client.post(path, json=payload)
    assert submitted.status_code == 200, submitted.text
    task_id = submitted.json()["task_id"]
    assert runner.wait_for_completion(task_id, timeout=60)
    task = runner.get_task(task_id)
    assert task is not None
    return task


def _assert_story_outputs(tmp_path: Path, project_payload: dict, expected_pages: int) -> None:
    project = project_payload["project"]
    pages = project_payload["pages"]
    assets = project_payload["assets"]
    project_id = project["project_id"]
    output_dir = tmp_path / "outputs" / "picturebooks" / project_id
    report_path = output_dir / "reports" / "绘本生成报告.md"
    manifest_path = output_dir / "绘本复刻清单.json"
    bundle_path = output_dir / "绘本资产包.zip"
    legacy_report_path = output_dir / "reports" / "picturebook-report.md"
    legacy_manifest_path = output_dir / "manifest.json"
    legacy_bundle_path = output_dir / "picturebook-assets.zip"

    assert len(pages) == expected_pages
    assert report_path.exists()
    assert manifest_path.exists()
    assert bundle_path.exists()
    assert legacy_report_path.exists()
    assert legacy_manifest_path.exists()
    assert legacy_bundle_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["project"]["project_id"] == project_id
    assert manifest["project"]["generation_mode"] == project["generation_mode"]
    assert manifest["outputs"]["video_path"].endswith("final.mp4")

    page_durations = [page["duration_ms"] for page in pages]
    assert all(duration and duration > 0 for duration in page_durations)

    image_with_text_assets = [asset for asset in assets if asset["asset_type"] == "image_with_text"]
    audio_assets = [asset for asset in assets if asset["asset_type"] == "audio"]
    subtitle_assets = [asset for asset in assets if asset["asset_type"] == "subtitle"]
    video_assets = [asset for asset in assets if asset["asset_type"] == "video"]
    assert len(image_with_text_assets) == expected_pages
    assert len(audio_assets) == expected_pages
    assert len(subtitle_assets) >= 1
    assert len(video_assets) >= 1
    assert all(asset["path"].endswith(".png") for asset in image_with_text_assets)

    with ZipFile(bundle_path) as archive:
        names = set(archive.namelist())
    assert "video/final.mp4" in names
    assert "reports/绘本生成报告.md" in names
    assert "绘本复刻清单.json" in names
    assert any(name.endswith(".png") for name in names)
    assert any(name.endswith(".wav") for name in names)


@pytest.fixture(autouse=True)
def _reset_runner():
    from taletoon.api import workbench_routes
    from taletoon.workbench import runner as runner_module

    saved_runner = runner_module.runner
    fresh_runner = WorkbenchTaskRunner()
    runner_module.runner = fresh_runner
    workbench_routes.runner = fresh_runner
    yield fresh_runner
    runner_module.runner = saved_runner
    workbench_routes.runner = saved_runner


def test_story_mode_full_pipeline_acceptance_with_source_aggregation(
    tmp_path: Path, monkeypatch, _reset_runner: WorkbenchTaskRunner
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    _install_stub_generation(monkeypatch)
    _create_local_video_run(
        database_url,
        run_id="story-a",
        title="Warm Garden Story",
        summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
        storyboard_json={"shots": [{"summary": "森林入口"}]},
        visual_style_json={"style_summary": "warm watercolor storybook"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={"character_prompt": "Original rabbit explorer."},
        report_path="/tmp/story-a.md",
    )
    _create_local_video_run(
        database_url,
        run_id="story-b",
        title="Soft Hill Story",
        summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
        storyboard_json={"shots": [{"summary": "山坡远景"}]},
        visual_style_json={"style_summary": "soft pastel storybook"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={"character_prompt": "Original squirrel guide."},
        report_path="/tmp/story-b.md",
    )
    _create_local_video_run(
        database_url,
        run_id="story-failed",
        title="Broken Story Report",
        analysis_status="failed",
        report_path="/tmp/story-failed.md",
        error_message="provider timeout",
    )

    client = _create_client()
    created = client.post(
        "/picturebooks",
        json={
            "title": "小熊找苹果",
            "target_word": "apple",
            "target_word_cn": "苹果",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["story-a", "story-b", "story-failed"],
            "primary_source_local_video_run_id": "story-a",
            "topic_name": "小熊找苹果",
            "topic_brief": "小熊在花园里寻找苹果并学会分享。",
            "primary_learning_word": "brave",
            "target_vocabulary": ["bear", "apple", "garden"],
            "target_duration_seconds": 36,
            "page_count": 8,
            "subtitle_style": {"mode": "storybook_yellow_top_v1"},
        },
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["project_id"]

    listed_sources = client.get("/picturebooks/sources/local-video", params={"limit": 10, "offset": 0})
    assert listed_sources.status_code == 200
    assert [item["run_id"] for item in listed_sources.json()["sources"]] == ["story-b", "story-a"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={
            "target_word": "apple",
            "target_word_cn": "苹果",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["story-a", "story-b", "story-failed"],
            "primary_source_local_video_run_id": "story-a",
            "topic_name": "小熊找苹果",
            "topic_brief": "小熊在花园里寻找苹果并学会分享。",
            "primary_learning_word": "brave",
            "target_vocabulary": ["bear", "apple", "garden"],
            "target_duration_seconds": 36,
            "page_count": 8,
            "subtitle_style": {"mode": "storybook_yellow_top_v1"},
        },
    )
    assert planned.status_code == 200, planned.text
    assert len(planned.json()["pages"]) == 8

    sources = client.get(f"/picturebooks/{project_id}/sources")
    assert sources.status_code == 200
    aggregated = sources.json()["aggregated"]
    assert aggregated["primary_style"]["run_id"] == "story-a"
    assert aggregated["story_patterns"]["core_template"] == "问题开场 -> 冒险 -> 收尾"
    assert "source story-failed failed: provider timeout" in aggregated["warnings"]

    quality = client.get(f"/picturebooks/{project_id}/quality")
    assert quality.status_code == 200
    assert quality.json()["has_blocking_issues"] is False

    task = _submit_and_wait(
        _reset_runner,
        client,
        "/workbench/tasks/picturebook-full-pipeline",
        {"project_id": project_id},
    )
    assert task["status"] == "succeeded"

    project_payload = client.get(f"/picturebooks/{project_id}").json()
    assert project_payload["project"]["generation_mode"] == "story_narrative_v1"
    _assert_story_outputs(tmp_path, project_payload, expected_pages=8)


def test_theme_mode_full_pipeline_acceptance_with_quality_and_outputs(
    tmp_path: Path, monkeypatch, _reset_runner: WorkbenchTaskRunner
) -> None:
    _configure_env(monkeypatch, tmp_path)
    _install_stub_generation(monkeypatch)
    client = _create_client()

    created = client.post(
        "/picturebooks",
        json={
            "title": "颜色主题绘本",
            "target_word": "red",
            "target_word_cn": "红色",
            "generation_mode": "simple_theme_v1",
            "template_id": "simple_theme_v1",
            "primary_learning_word": "red",
            "target_vocabulary": ["red", "apple", "ball"],
            "topic_name": "Red Things",
            "topic_brief": "认识常见的红色物体。",
            "target_duration_seconds": 24,
            "page_count": 6,
            "subtitle_style": {"mode": "storybook_yellow_top_v1"},
        },
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["project_id"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={
            "target_word": "red",
            "target_word_cn": "红色",
            "generation_mode": "simple_theme_v1",
            "template_id": "simple_theme_v1",
            "primary_learning_word": "red",
            "target_vocabulary": ["red", "apple", "ball"],
            "topic_name": "Red Things",
            "topic_brief": "认识常见的红色物体。",
            "target_duration_seconds": 24,
            "page_count": 6,
            "subtitle_style": {"mode": "storybook_yellow_top_v1"},
        },
    )
    assert planned.status_code == 200, planned.text
    assert len(planned.json()["pages"]) == 6

    quality = client.get(f"/picturebooks/{project_id}/quality")
    assert quality.status_code == 200
    assert quality.json()["has_blocking_issues"] is False

    task = _submit_and_wait(
        _reset_runner,
        client,
        "/workbench/tasks/picturebook-full-pipeline",
        {"project_id": project_id},
    )
    assert task["status"] == "succeeded"

    project_payload = client.get(f"/picturebooks/{project_id}").json()
    assert project_payload["project"]["generation_mode"] == "simple_theme_v1"
    _assert_story_outputs(tmp_path, project_payload, expected_pages=6)


def test_legacy_pipeline_regression_still_runs_end_to_end(
    tmp_path: Path, monkeypatch, _reset_runner: WorkbenchTaskRunner
) -> None:
    _configure_env(monkeypatch, tmp_path)
    _install_stub_generation(monkeypatch)
    client = _create_client()

    created = client.post(
        "/picturebooks",
        json={"title": "土豆绘本", "target_word": "potato", "target_word_cn": "土豆", "page_count": 4},
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["project_id"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={"target_word": "potato", "target_word_cn": "土豆", "page_count": 4},
    )
    assert planned.status_code == 200, planned.text
    assert len(planned.json()["pages"]) == 4
    assert planned.json()["project"]["generation_mode"] == "legacy"

    task = _submit_and_wait(
        _reset_runner,
        client,
        "/workbench/tasks/picturebook-full-pipeline",
        {"project_id": project_id},
    )
    assert task["status"] == "succeeded"

    project_payload = client.get(f"/picturebooks/{project_id}").json()
    assert project_payload["project"]["generation_mode"] == "legacy"
    assert client.get(f"/picturebooks/{project_id}/sources").json() == {
        "project_id": project_id,
        "reports": [],
        "aggregated": {},
    }
    _assert_story_outputs(tmp_path, project_payload, expected_pages=4)
