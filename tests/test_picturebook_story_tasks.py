from __future__ import annotations

from io import BytesIO
from pathlib import Path
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from taletoon.api.workbench_routes import router as workbench_router
from taletoon.db.session import session_scope
from taletoon.picturebook.image_pipeline import generate_picturebook_images
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.repositories import (
    create_picturebook_project,
    list_picturebook_pages,
    replace_picturebook_pages,
)
from taletoon.picturebook.schemas import (
    AudioBytesResult,
    ImageGenerationSummary,
    PicturebookCreateRequest,
    PicturebookPlanRequest,
    VideoComposeSummary,
)
from taletoon.picturebook.tts_client import TtsGenerationError, generate_picturebook_tts
from taletoon.picturebook.video_composer import PicturebookVideoError, compose_picturebook_video
from taletoon.workbench.runner import WorkbenchTaskRunner


def _configure_env(monkeypatch, tmp_path: Path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'workbench.db'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(workbench_router)
    return TestClient(app)


def _png_bytes(size: tuple[int, int] = (640, 960)) -> bytes:
    from PIL import Image

    image = Image.new("RGB", size, color=(240, 245, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(duration_ms: int = 1400, sample_rate: int = 8000) -> bytes:
    buffer = BytesIO()
    frames = int(sample_rate * duration_ms / 1000)
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


def _write_fake_outputs(tmp_path: Path, project_id: str) -> dict[str, str]:
    report_path = tmp_path / "outputs" / "picturebooks" / project_id / "picturebook-report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("# picturebook report\n", encoding="utf-8")
    return {"report_path": str(report_path), "asset_bundle_path": ""}


def _create_project(session, *, generation_mode: str = "simple_theme_v1", page_count: int = 4) -> tuple[str, list[str]]:
    create_request = PicturebookCreateRequest(
        title="故事模式绘本",
        target_word="apple",
        target_word_cn="苹果",
        generation_mode=generation_mode,
        template_id="simple_theme_v1" if generation_mode == "simple_theme_v1" else "object_intro_4_shots",
        primary_learning_word="apple" if generation_mode == "simple_theme_v1" else "",
        target_vocabulary=["apple", "banana", "pear"] if generation_mode == "simple_theme_v1" else [],
        page_count=page_count,
    )
    plan_request = PicturebookPlanRequest(
        target_word="apple",
        target_word_cn="苹果",
        generation_mode=generation_mode,
        template_id="simple_theme_v1" if generation_mode == "simple_theme_v1" else "object_intro_4_shots",
        primary_learning_word="apple" if generation_mode == "simple_theme_v1" else "",
        target_vocabulary=["apple", "banana", "pear"] if generation_mode == "simple_theme_v1" else [],
        page_count=page_count,
    )
    project = create_picturebook_project(session, create_request)
    plan = build_picturebook_plan(plan_request)
    for index, page in enumerate(plan.pages, start=1):
        english = f"I see apple {index}."
        chinese = f"我看见苹果 {index}。"
        page.english_sentence = english
        page.chinese_gloss = chinese
        page.tts_text = english
        page.visual_prompt = f"same little bear sees apple {index} in a safe garden"
        page.camera_prompt = "medium shot"
        page.action_prompt = "The same mascot smiles."
        page.negative_prompt = "no watermark, no logo, no copied reference, keep same characters"
        page.data = {
            **(page.data or {}),
            "target_word": "apple" if generation_mode != "legacy" else "potato",
            "target_word_cn": "苹果" if generation_mode != "legacy" else "土豆",
            "target_vocabulary": ["apple"] if generation_mode != "legacy" else ["potato"],
            "scene_role": "title" if index == 1 else ("result" if index == len(plan.pages) else "scene"),
            "previous_state": "" if index == 1 else f"state-{index - 1}",
            "next_state": f"state-{index}",
            "continuity_constraints": ["same little bear", "same safe garden"],
            "prompt_sections": {
                "page_no": index,
                "negative_prompt": "no watermark, no logo, no copied reference, same character",
                "character_consistency": {"rule": "same consistent character design across every page"},
                "text_policy": {"rule": "no source voice, no source copy, no watermark or logo"},
            },
        }
    if generation_mode == "legacy":
        for index, page in enumerate(plan.pages, start=1):
            english = f"This is a potato {index}."
            page.english_sentence = english
            page.chinese_gloss = f"这是土豆 {index}。"
            page.tts_text = english
            page.visual_prompt = f"same preschool child points to potato {index} on a safe table"
            page.data["target_word"] = "potato"
            page.data["target_word_cn"] = "土豆"
            page.data["target_vocabulary"] = ["potato"]
    replace_picturebook_pages(session, project, plan.pages)
    pages = list_picturebook_pages(session, project.project_id)
    return project.project_id, [page.page_id for page in pages]


def _wait_for_terminal(runner: WorkbenchTaskRunner, task_id: str) -> dict:
    assert runner.wait_for_completion(task_id, timeout=60)
    task = runner.get_task(task_id)
    assert task is not None
    return task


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


def test_picturebook_image_task_events_include_generation_mode_attempt_and_error_code(
    monkeypatch, tmp_path: Path, _reset_runner: WorkbenchTaskRunner
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        project_id, _page_ids = _create_project(session, generation_mode="simple_theme_v1")

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )

    import taletoon.picturebook.image_pipeline as image_pipeline
    import taletoon.picturebook.reporting as reporting

    def fake_generate(session, *, project_id: str, page_ids=None, regenerate=False, progress=None):
        progress("analyzing", "info", "正在生成第 2/4 张绘本图片", {"page_no": 2, "attempt": 1})
        progress(
            "analyzing",
            "error",
            "第 2/4 张图片生成失败：provider rejected prompt",
            {"page_no": 2, "attempt": 1, "error_code": "image_generation_failed"},
        )
        return ImageGenerationSummary(project_id=project_id, generated=3, failed=1, failed_pages=[2])

    monkeypatch.setattr(image_pipeline, "generate_picturebook_images", fake_generate)
    monkeypatch.setattr(
        reporting, "write_picturebook_outputs", lambda session, project_id: _write_fake_outputs(tmp_path, project_id)
    )

    task = _reset_runner.submit_picturebook_images(project_id=project_id)
    final = _wait_for_terminal(_reset_runner, task["task_id"])

    assert final["status"] == "succeeded"
    assert any(
        event["details"]["generation_mode"] == "simple_theme_v1"
        and event["details"]["page_no"] == 2
        and event["details"]["attempt"] == 1
        and event["details"]["error_code"] == "image_generation_failed"
        for event in final["events"]
        if event["details"]
    )


def test_picturebook_quality_errors_block_image_and_video_tasks_but_warnings_do_not(
    monkeypatch, tmp_path: Path, _reset_runner: WorkbenchTaskRunner
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        project_id, _page_ids = _create_project(session, generation_mode="simple_theme_v1")

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )

    import taletoon.picturebook.image_pipeline as image_pipeline
    import taletoon.picturebook.quality as quality
    import taletoon.picturebook.reporting as reporting
    import taletoon.picturebook.video_composer as video_composer

    image_calls = {"count": 0}
    video_calls = {"count": 0}

    monkeypatch.setattr(
        quality,
        "run_project_quality_checks",
        lambda session, project_id: {
            "project_id": project_id,
            "continuity_issues": [],
            "script_issues": [{"code": "quality.target_word_not_covered", "severity": "error", "page_no": 2}],
            "prompt_issues": [],
            "has_blocking_issues": True,
        },
    )

    def blocked_image(*args, **kwargs):
        image_calls["count"] += 1
        return ImageGenerationSummary(project_id=project_id, generated=4)

    def blocked_video(*args, **kwargs):
        video_calls["count"] += 1
        return VideoComposeSummary(project_id=project_id, video_path="x", subtitle_path="y", duration_ms=1000)

    monkeypatch.setattr(image_pipeline, "generate_picturebook_images", blocked_image)
    monkeypatch.setattr(video_composer, "compose_picturebook_video", blocked_video)
    monkeypatch.setattr(
        reporting, "write_picturebook_outputs", lambda session, project_id: _write_fake_outputs(tmp_path, project_id)
    )

    image_task = _reset_runner.submit_picturebook_images(project_id=project_id)
    image_final = _wait_for_terminal(_reset_runner, image_task["task_id"])
    assert image_final["status"] == "failed"
    assert image_final["error_code"] == "picturebook_quality_blocked"
    assert image_calls["count"] == 0

    video_task = _reset_runner.submit_picturebook_video(project_id=project_id)
    video_final = _wait_for_terminal(_reset_runner, video_task["task_id"])
    assert video_final["status"] == "failed"
    assert video_final["error_code"] == "picturebook_quality_blocked"
    assert video_calls["count"] == 0

    monkeypatch.setattr(
        quality,
        "run_project_quality_checks",
        lambda session, project_id: {
            "project_id": project_id,
            "continuity_issues": [],
            "script_issues": [
                {
                    "code": "quality.english_missing_terminal_punctuation",
                    "severity": "warning",
                    "page_no": 2,
                }
            ],
            "prompt_issues": [],
            "has_blocking_issues": False,
        },
    )
    monkeypatch.setattr(
        image_pipeline,
        "generate_picturebook_images",
        lambda session, *, project_id, page_ids=None, regenerate=False, progress=None: ImageGenerationSummary(
            project_id=project_id,
            generated=4,
        ),
    )
    monkeypatch.setattr(
        video_composer,
        "compose_picturebook_video",
        lambda session, *, project_id, subtitle_mode="english_only", bgm_asset_path=None, voice_volume=1.0, bgm_volume=0.18, progress=None: (
            VideoComposeSummary(
                project_id=project_id,
                video_path=str(tmp_path / "final.mp4"),
                subtitle_path=str(tmp_path / "subtitles.srt"),
                duration_ms=1000,
            )
        ),
    )

    warning_image_task = _reset_runner.submit_picturebook_images(project_id=project_id)
    warning_image_final = _wait_for_terminal(_reset_runner, warning_image_task["task_id"])
    assert warning_image_final["status"] == "succeeded"

    warning_video_task = _reset_runner.submit_picturebook_video(project_id=project_id)
    warning_video_final = _wait_for_terminal(_reset_runner, warning_video_task["task_id"])
    assert warning_video_final["status"] == "succeeded"


def test_retrying_failed_pages_only_regenerates_missing_story_assets(monkeypatch, tmp_path: Path) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)

    with session_scope(database_url) as session:
        project_id, page_ids = _create_project(session, generation_mode="simple_theme_v1")
        total_pages = len(page_ids)

        image_calls: list[str] = []

        def flaky_image_provider(prompt: str) -> bytes:
            image_calls.append(prompt)
            if len(image_calls) == 2:
                raise RuntimeError("page 2 failed")
            return _png_bytes()

        first_image_summary = generate_picturebook_images(session, project_id=project_id, provider=flaky_image_provider)
        assert first_image_summary.generated == total_pages - 1
        assert first_image_summary.failed == 1
        assert first_image_summary.failed_pages == [2]

        retry_image_prompts: list[str] = []
        retry_image_summary = generate_picturebook_images(
            session,
            project_id=project_id,
            provider=lambda prompt: retry_image_prompts.append(prompt) or _png_bytes(),
        )
        assert retry_image_summary.generated == 1
        assert retry_image_summary.skipped == total_pages - 1
        assert retry_image_summary.failed == 0
        assert len(retry_image_prompts) == 1

        tts_calls: list[str] = []

        def flaky_tts_provider(text: str, _voice: str, _speed: float) -> AudioBytesResult:
            tts_calls.append(text)
            if len(tts_calls) == 4:
                raise TtsGenerationError("page 4 failed")
            return AudioBytesResult(
                audio_bytes=_wav_bytes(),
                duration_ms=1400,
                mime_type="audio/wav",
                extension=".wav",
            )

        first_tts_summary = generate_picturebook_tts(session, project_id=project_id, provider=flaky_tts_provider)
        assert first_tts_summary.generated == total_pages - 1
        assert first_tts_summary.failed == 1
        assert first_tts_summary.failed_pages == [4]

        with pytest.raises(PicturebookVideoError, match="第 4 页缺少英文配音"):
            compose_picturebook_video(session, project_id=project_id, ffmpeg_runner=lambda cmd: None)

        retry_tts_texts: list[str] = []
        retry_tts_summary = generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda text, _voice, _speed: (
                AudioBytesResult(
                    audio_bytes=_wav_bytes(),
                    duration_ms=1400,
                    mime_type="audio/wav",
                    extension=".wav",
                )
                if not retry_tts_texts.append(text)
                else AudioBytesResult(
                    audio_bytes=_wav_bytes(),
                    duration_ms=1400,
                    mime_type="audio/wav",
                    extension=".wav",
                )
            ),
        )
        assert retry_tts_summary.generated == 1
        assert retry_tts_summary.skipped == total_pages - 1
        assert retry_tts_summary.failed == 0
        assert len(retry_tts_texts) == 1

        composed = compose_picturebook_video(
            session,
            project_id=project_id,
            ffmpeg_runner=lambda cmd: (
                Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True),
                Path(cmd[-1]).write_bytes(b"fake mp4"),
            ),
        )
        assert composed.video_path.endswith("final.mp4")


def test_picturebook_task_routes_keep_legacy_projects_compatible(
    monkeypatch, tmp_path: Path, _reset_runner: WorkbenchTaskRunner
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        project_id, _page_ids = _create_project(session, generation_mode="legacy")

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )

    import taletoon.picturebook.image_pipeline as image_pipeline
    import taletoon.picturebook.reporting as reporting

    monkeypatch.setattr(
        image_pipeline,
        "generate_picturebook_images",
        lambda session, *, project_id, page_ids=None, regenerate=False, progress=None: ImageGenerationSummary(
            project_id=project_id,
            generated=4,
        ),
    )
    monkeypatch.setattr(
        reporting, "write_picturebook_outputs", lambda session, project_id: _write_fake_outputs(tmp_path, project_id)
    )

    client = _create_client()
    response = client.post("/workbench/tasks/picturebook-images", json={"project_id": project_id})

    assert response.status_code == 200
    final = _wait_for_terminal(_reset_runner, response.json()["task_id"])
    assert final["status"] == "succeeded"
    assert any(event["details"]["generation_mode"] == "legacy" for event in final["events"] if event["details"])
