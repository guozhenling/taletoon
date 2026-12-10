from io import BytesIO
import subprocess
import urllib.error
import wave

from PIL import Image

from taletoon.db.session import session_scope
from taletoon.image_generation.client import ImageGenerationError
from taletoon.picturebook.image_pipeline import (
    PICTUREBOOK_IMAGE_TIMEOUT_SECONDS,
    _default_image_provider,
    generate_picturebook_images,
)
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.reporting import write_picturebook_outputs
from taletoon.picturebook.repositories import (
    create_picturebook_project,
    get_picturebook_project,
    list_picturebook_assets,
    list_picturebook_pages,
    replace_picturebook_pages,
)
from taletoon.picturebook.schemas import AudioBytesResult, PicturebookCreateRequest, PicturebookPlanRequest
from taletoon.picturebook.tts_client import generate_picturebook_tts
from taletoon.picturebook.video_composer import PicturebookVideoError, _run_ffmpeg, compose_picturebook_video


def _png_bytes(size: tuple[int, int] = (640, 960)) -> bytes:
    image = Image.new("RGB", size, color=(230, 240, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(duration_ms: int = 2300, sample_rate: int = 8000) -> bytes:
    buffer = BytesIO()
    frames = int(sample_rate * duration_ms / 1000)
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


def _create_planned_project(session, page_count: int = 4) -> str:
    project = create_picturebook_project(
        session,
        PicturebookCreateRequest(
            title="土豆绘本",
            target_word="potato",
            target_word_cn="土豆",
            page_count=page_count,
        ),
    )
    plan = build_picturebook_plan(
        PicturebookPlanRequest(target_word="potato", target_word_cn="土豆", page_count=page_count)
    )
    replace_picturebook_pages(session, project, plan.pages)
    return project.project_id


def _first_page_id(session, project_id: str) -> str:
    return list_picturebook_pages(session, project_id)[0].page_id


def test_picturebook_generation_pipeline_with_mocked_providers(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project = create_picturebook_project(
            session,
            PicturebookCreateRequest(title="土豆绘本", target_word="potato", target_word_cn="土豆"),
        )
        plan = build_picturebook_plan(PicturebookPlanRequest(target_word="potato", target_word_cn="土豆"))
        replace_picturebook_pages(session, project, plan.pages)
        project_id = project.project_id

        images = generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())
        assert images.generated == 4

        tts = generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda text, _voice, _speed: AudioBytesResult(
                audio_bytes=b"audio-" + text.encode("utf-8"),
                duration_ms=1200,
            ),
        )
        assert tts.generated == 4

        def fake_ffmpeg(cmd: list[str]) -> None:
            assert "scale=1080:1920:force_original_aspect_ratio=decrease" in " ".join(cmd)
            assert "pad=1080:1920:(ow-iw)/2:(oh-ih)/2" in " ".join(cmd)
            assert "-filter_complex" in cmd
            assert "concat=n=4:v=1:a=1" in " ".join(cmd)
            assert "-c:a" in cmd
            assert "aac" in cmd
            output = cmd[-1]
            from pathlib import Path

            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"fake mp4")

        video = compose_picturebook_video(session, project_id=project_id, ffmpeg_runner=fake_ffmpeg)
        outputs = write_picturebook_outputs(session, project_id=project_id)
        assets = list_picturebook_assets(session, project_id)

        assert video.video_path.endswith("final.mp4")
        assert outputs["report_path"].endswith("picturebook-report.md")
        assert len(assets) >= 12


def test_picturebook_video_normalizes_mixed_image_sizes_before_concat(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    image_sizes = iter([(941, 1672), (941, 1672), (1254, 1254), (1254, 1254), (941, 1672)])
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=5)
        generate_picturebook_images(
            session, project_id=project_id, provider=lambda _prompt: _png_bytes(next(image_sizes))
        )
        generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda _text, _voice, _speed: AudioBytesResult(
                audio_bytes=_wav_bytes(1200),
                duration_ms=1200,
                mime_type="audio/wav",
                extension=".wav",
            ),
        )

        def fake_ffmpeg(cmd: list[str]) -> None:
            joined = " ".join(cmd)
            assert joined.count("scale=1080:1920:force_original_aspect_ratio=decrease") == 5
            assert joined.count("pad=1080:1920:(ow-iw)/2:(oh-ih)/2") == 5
            assert "concat=n=5:v=1:a=1" in joined
            from pathlib import Path

            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).write_bytes(b"fake mp4")

        video = compose_picturebook_video(session, project_id=project_id, ffmpeg_runner=fake_ffmpeg)

        assert video.duration_ms == 6000


def test_picturebook_video_uses_real_audio_duration_for_image_timeline(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=3)
        generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())
        generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda _text, _voice, _speed: AudioBytesResult(
                audio_bytes=_wav_bytes(2300),
                duration_ms=100,
                mime_type="audio/wav",
                extension=".wav",
            ),
        )

        def fake_ffmpeg(cmd: list[str]) -> None:
            from pathlib import Path

            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).write_bytes(b"fake mp4")

        video = compose_picturebook_video(session, project_id=project_id, ffmpeg_runner=fake_ffmpeg)
        concat_text = (tmp_path / "outputs" / "picturebooks" / project_id / "video" / "concat.txt").read_text()

        assert video.duration_ms == 6900
        assert "duration 2.300" in concat_text
        assert concat_text.count("file '") == 3


def test_picturebook_video_can_mix_optional_local_bgm(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bgm_path = tmp_path / "bgm.wav"
    bgm_path.write_bytes(_wav_bytes(5000))
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=3)
        generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())
        generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda _text, _voice, _speed: AudioBytesResult(
                audio_bytes=_wav_bytes(1200),
                duration_ms=1200,
                mime_type="audio/wav",
                extension=".wav",
            ),
        )

        def fake_ffmpeg(cmd: list[str]) -> None:
            joined = " ".join(cmd)
            assert "-stream_loop" in cmd
            assert str(bgm_path.resolve()) in cmd
            assert "volume=1.0" in joined
            assert "volume=0.18" in joined
            assert "amix=inputs=2:duration=first" in joined
            assert "-map [a]" in joined
            from pathlib import Path

            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).write_bytes(b"fake mp4")

        video = compose_picturebook_video(
            session,
            project_id=project_id,
            bgm_asset_path=str(bgm_path),
            ffmpeg_runner=fake_ffmpeg,
        )

        assert video.duration_ms == 3600


def test_ffmpeg_error_surfaces_stderr(monkeypatch) -> None:
    monkeypatch.setattr("taletoon.picturebook.video_composer.shutil.which", lambda _name: "/usr/bin/ffmpeg")

    def fake_run(*_args, **_kwargs):
        raise subprocess.CalledProcessError(
            187,
            ["ffmpeg"],
            stderr=b"[libx264] width not divisible by 2 (941x1672)\nConversion failed!",
        )

    monkeypatch.setattr("taletoon.picturebook.video_composer.subprocess.run", fake_run)

    try:
        _run_ffmpeg(["ffmpeg", "-i", "input", "output.mp4"])
    except PicturebookVideoError as exc:
        assert "ffmpeg 合成失败" in str(exc)
        assert "width not divisible by 2" in str(exc)
    else:
        raise AssertionError("expected PicturebookVideoError")


def test_picturebook_image_pipeline_emits_page_progress(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    events = []
    with session_scope(db_url) as session:
        project = create_picturebook_project(
            session,
            PicturebookCreateRequest(title="土豆绘本", target_word="potato", target_word_cn="土豆"),
        )
        plan = build_picturebook_plan(PicturebookPlanRequest(target_word="potato", target_word_cn="土豆"))
        replace_picturebook_pages(session, project, plan.pages)

        generate_picturebook_images(
            session,
            project_id=project.project_id,
            provider=lambda _prompt: _png_bytes(),
            progress=lambda stage, level, message, details=None: events.append((stage, level, message, details)),
        )

    assert any("正在生成第 1/4 张绘本图片" in event[2] for event in events)
    assert any("第 4/4 张绘本图片已保存" in event[2] for event in events)


def test_generate_picturebook_images_uses_bilingual_integrated_subtitles(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=3)
        project = get_picturebook_project(session, project_id)
        project.style_bible = {
            **(project.style_bible or {}),
            "subtitle_style": {"mode": "bilingual_integrated", "position": "top_left"},
        }

        summary = generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())
        assets = list_picturebook_assets(session, project_id)
        text_asset = next(asset for asset in assets if asset.asset_type == "image_with_text")
        metadata = dict(text_asset.asset_metadata or {})

    assert summary.generated == 3
    assert metadata["subtitle_style"]["mode"] == "bilingual_integrated"
    assert metadata["subtitle_english"]
    assert metadata["subtitle_chinese"]


def test_default_picturebook_image_provider_uses_600_second_timeout(monkeypatch) -> None:
    seen = {}

    def fake_generate_image_bytes(request):
        seen["timeout"] = request.timeout
        return [_png_bytes()]

    monkeypatch.setattr("taletoon.picturebook.image_pipeline.generate_image_bytes", fake_generate_image_bytes)

    _default_image_provider("cute potato")

    assert seen["timeout"] == PICTUREBOOK_IMAGE_TIMEOUT_SECONDS == 600


def test_generate_picturebook_images_uses_structured_provider_prompt(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    prompts = []
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session)

        def provider(prompt: str) -> bytes:
            prompts.append(prompt)
            return _png_bytes()

        summary = generate_picturebook_images(session, project_id=project_id, provider=provider)

    assert summary.generated == 4
    assert prompts
    assert '"type": "Toddler English picturebook page"' in prompts[0]
    assert '"text_policy"' in prompts[0]
    assert "\n" in prompts[0]


def test_image_asset_stores_provider_prompt_and_sections(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session)

        generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())

        assets = list_picturebook_assets(session, project_id)
        raw_image = next(asset for asset in assets if asset.asset_type == "image")
        raw_prompt = raw_image.prompt
        raw_metadata = raw_image.asset_metadata

    assert '"learning_sentence"' in raw_prompt
    assert raw_metadata["provider_prompt_version"] == "picturebook_gpt_image_2_v1"
    assert "prompt_sections" in raw_metadata


def test_image_generation_retries_network_errors(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    calls = {"count": 0}
    events = []
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=3)

        def provider(prompt: str) -> bytes:
            calls["count"] += 1
            if calls["count"] == 1:
                raise urllib.error.URLError("SSL: UNEXPECTED_EOF_WHILE_READING")
            return _png_bytes()

        summary = generate_picturebook_images(
            session,
            project_id=project_id,
            page_ids=[_first_page_id(session, project_id)],
            provider=provider,
            progress=lambda stage, level, message, details=None: events.append((stage, level, message, details or {})),
        )

    assert summary.generated == 1
    assert summary.failed == 0
    assert calls["count"] == 2
    assert any("第 1/2 次尝试" in message for _, _, message, _ in events)
    assert any("将重试" in message for _, _, message, _ in events)


def test_image_generation_does_not_retry_provider_validation_error(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    calls = {"count": 0}
    with session_scope(db_url) as session:
        project_id = _create_planned_project(session, page_count=3)

        def provider(prompt: str) -> bytes:
            calls["count"] += 1
            raise ImageGenerationError("HTTP 400 from image API: bad prompt")

        summary = generate_picturebook_images(
            session,
            project_id=project_id,
            page_ids=[_first_page_id(session, project_id)],
            provider=provider,
        )

    assert summary.generated == 0
    assert summary.failed == 1
    assert summary.failed_pages == [1]


def test_image_generation_failure_event_contains_page_attempt_and_error_code(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    database_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    with session_scope(database_url) as session:
        project_id = _create_planned_project(session, page_count=3)
        page_id = _first_page_id(session, project_id)
        events = []

        def failing_provider(_prompt: str) -> bytes:
            raise ValueError("provider rejected prompt")

        summary = generate_picturebook_images(
            session,
            project_id=project_id,
            page_ids=[page_id],
            provider=failing_provider,
            progress=lambda stage, level, message, details=None: events.append(details or {}),
        )

    assert summary.failed == 1
    failure = next(details for details in events if details.get("error_code") == "image_generation_failed")
    assert failure["page_no"] == 1
    assert failure["attempt"] == 1
