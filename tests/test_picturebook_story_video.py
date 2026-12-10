from __future__ import annotations

from io import BytesIO
from pathlib import Path
import wave

from PIL import Image

from taletoon.db.session import session_scope
from taletoon.picturebook.image_pipeline import generate_picturebook_images
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.repositories import (
    create_picturebook_project,
    list_picturebook_assets,
    list_picturebook_pages,
    replace_picturebook_pages,
)
from taletoon.picturebook.schemas import AudioBytesResult, PicturebookCreateRequest, PicturebookPlanRequest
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


def _create_story_project(session) -> str:
    project = create_picturebook_project(
        session,
        PicturebookCreateRequest(
            title="Little Bear Story",
            target_word="brave",
            target_word_cn="勇敢",
            generation_mode="story_narrative_v1",
            primary_learning_word="brave",
            target_vocabulary=["apple", "friend"],
            page_count=4,
            target_duration_seconds=24,
        ),
    )
    plan = build_picturebook_plan(
        PicturebookPlanRequest(
            target_word="brave",
            target_word_cn="勇敢",
            generation_mode="story_narrative_v1",
            primary_learning_word="brave",
            target_vocabulary=["apple", "friend"],
            page_count=4,
            target_duration_seconds=24,
        )
    )
    project.character_bible = plan.character_bible
    project.style_bible = plan.style_bible
    project.safety_rules = plan.safety_rules
    project.settings = {
        **(project.settings or {}),
        "voice_prompt": plan.voice_prompt,
        "bgm_prompt": plan.bgm_prompt,
    }
    replace_picturebook_pages(session, project, plan.pages)
    return project.project_id


def test_story_tts_uses_story_narration_prompt_and_faster_default_speed(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    seen_calls: list[tuple[str, str, float, str | None]] = []

    with session_scope(db_url) as session:
        project_id = _create_story_project(session)

        def provider(text: str, voice: str, speed: float, narration_prompt: str | None = None) -> AudioBytesResult:
            seen_calls.append((text, voice, speed, narration_prompt))
            return AudioBytesResult(
                audio_bytes=_wav_bytes(1750, sample_value=1200),
                duration_ms=1750,
                mime_type="audio/wav",
                extension=".wav",
            )

        summary = generate_picturebook_tts(session, project_id=project_id, provider=provider)
        page_durations = [page.duration_ms for page in list_picturebook_pages(session, project_id)]
        audio_metadata = [
            dict(asset.asset_metadata or {})
            for asset in list_picturebook_assets(session, project_id)
            if asset.asset_type == "audio"
        ]

    assert summary.generated == 8
    assert seen_calls
    assert all(speed == 1.08 for _text, _voice, speed, _prompt in seen_calls)
    assert all(
        prompt == "gentle original narrator voice, warm preschool pacing, clear English repetition"
        for _text, _voice, _speed, prompt in seen_calls
    )
    assert all(duration == 1750 for duration in page_durations)
    assert len(audio_metadata) == 8
    assert (
        audio_metadata[0]["voice_prompt"]
        == "gentle original narrator voice, warm preschool pacing, clear English repetition"
    )
    assert audio_metadata[0]["generation_mode"] == "story_narrative_v1"
    assert audio_metadata[0]["speed"] == 1.08


def test_story_video_uses_audio_timeline_30fps_story_motion_and_ignores_missing_bgm(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    seen_cmds: list[list[str]] = []

    with session_scope(db_url) as session:
        project_id = _create_story_project(session)
        generate_picturebook_images(session, project_id=project_id, provider=lambda _prompt: _png_bytes())

        durations = iter([1600, 1800, 2000, 2200, 2400, 2600, 2800, 3000])
        generate_picturebook_tts(
            session,
            project_id=project_id,
            provider=lambda _text, _voice, _speed: AudioBytesResult(
                audio_bytes=_wav_bytes(next(durations), sample_value=1000),
                duration_ms=999,
                mime_type="audio/wav",
                extension=".wav",
            ),
        )

        missing_bgm = tmp_path / "missing-bgm.wav"

        def fake_ffmpeg(cmd: list[str]) -> None:
            seen_cmds.append(cmd)
            output = Path(cmd[-1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"fake mp4 with audio")

        summary = compose_picturebook_video(
            session,
            project_id=project_id,
            bgm_asset_path=str(missing_bgm),
            ffmpeg_runner=fake_ffmpeg,
        )
        video_metadata = next(
            dict(asset.asset_metadata or {})
            for asset in list_picturebook_assets(session, project_id)
            if asset.asset_type == "video"
        )

    joined = " ".join(seen_cmds[0])

    assert summary.duration_ms == 18_400
    assert seen_cmds
    assert "scale=1080:1920:force_original_aspect_ratio=decrease" in joined
    assert "fps=30" in joined
    assert "zoompan" in joined
    assert "-framerate 1 -i" in joined
    assert "-framerate 1 -loop 1" not in joined
    assert "fade=t=in:st=0:d=0.15" in joined
    assert "fade=t=out" in joined
    assert "volume=0.001" not in joined
    assert "anullsrc" not in joined
    assert "-stream_loop" not in seen_cmds[0]
    assert video_metadata["motion_profile"] == "storybook_gentle"
    assert video_metadata["audio_duration_ms"] == 18_400
    assert video_metadata["bgm_applied"] is False
    assert len(video_metadata["page_timings"]) == 8
    assert video_metadata["page_timings"][0] == {
        "page_no": 1,
        "start_ms": 0,
        "duration_ms": 1600,
        "end_ms": 1600,
    }
