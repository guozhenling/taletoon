from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    PicturebookAsset,
    PicturebookProject,
)
from taletoon.picturebook.comic_segment_tts_service import generate_comic_segment_tts
from taletoon.picturebook.schemas import AudioBytesResult


def test_segment_tts_writes_audio_assets_with_segment_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[tuple[str, str, float]] = []

    def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
        calls.append((text, voice, speed))
        return AudioBytesResult(audio_bytes=b"audio", duration_ms=900, mime_type="audio/wav", extension=".wav")

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", settings={}))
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
            crop_rect_json={},
            character_ids_json=[],
            action="",
            state_snapshot_json={},
        )
        segment = FairyTaleNarrativeSegment(
            segment_id="segment",
            panel_id="panel",
            segment_no=1,
            subtitle_en="The frog waits.",
            subtitle_zh="青蛙在等待。",
            tts_text_en="The frog waits.",
        )
        session.add_all([page, panel, segment])
        session.commit()

        result = generate_comic_segment_tts(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            voice="Chloe",
            speed=1.2,
            provider=provider,
        )

        assert result["generated"] == 1
        assert calls == [("The frog waits.", "Chloe", 1.2)]
        assert segment.duration_ms == 900
        asset = session.query(PicturebookAsset).filter_by(asset_type="audio").one()
        assert asset.asset_metadata["segment_id"] == "segment"
        assert asset.asset_metadata["renderer"] == "fairy_tale_comic_media_v1"


def test_segment_tts_rejects_chinese_in_english_voice_track(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", settings={}))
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
            crop_rect_json={},
            character_ids_json=[],
            action="",
            state_snapshot_json={},
        )
        segment = FairyTaleNarrativeSegment(
            segment_id="segment",
            panel_id="panel",
            segment_no=1,
            subtitle_en="角色面对：The frog waits.",
            subtitle_zh="青蛙在等待。",
            tts_text_en="角色面对：The frog waits.",
        )
        session.add_all([page, panel, segment])
        session.commit()

        result = generate_comic_segment_tts(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=lambda text, voice, speed, instructions=None: AudioBytesResult(
                audio_bytes=b"audio", duration_ms=900, mime_type="audio/wav", extension=".wav"
            ),
        )

        assert result["generated"] == 0
        assert result["failed_segments"] == ["segment"]
        assert "包含中文" in result["failed_segment_details"][0]["error"]


def test_segment_tts_reuses_duplicate_voice_lines_in_same_episode(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
        calls.append(text)
        return AudioBytesResult(audio_bytes=b"audio", duration_ms=900, mime_type="audio/wav", extension=".wav")

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", settings={}))
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
        session.add(page)
        for number in (1, 2):
            panel = FairyTaleComicPanel(
                panel_id=f"panel-{number}",
                comic_page_id="page",
                panel_no=number,
                crop_rect_json={},
                character_ids_json=[],
                action="",
                state_snapshot_json={},
            )
            segment = FairyTaleNarrativeSegment(
                segment_id=f"segment-{number}",
                panel_id=panel.panel_id,
                segment_no=1,
                subtitle_en="The frog waits.",
                subtitle_zh="青蛙在等待。",
                tts_text_en="The frog waits.",
            )
            session.add_all([panel, segment])
        session.commit()

        result = generate_comic_segment_tts(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 2
        assert result["provider_calls"] == 1
        assert result["deduplicated_segments"] == 1
        assert calls == ["The frog waits."]


def test_segment_tts_ignores_duplicate_page_records_without_duplicate_provider_calls(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
        calls.append(text)
        return AudioBytesResult(audio_bytes=b"audio", duration_ms=900, mime_type="audio/wav", extension=".wav")

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", settings={}))
        session.add_all(
            [
                FairyTaleComicPage(
                    comic_page_id="page-old",
                    episode_id="episode",
                    visual_version_id="visual",
                    page_no=1,
                    layout_template="stacked_double",
                    status="confirmed",
                ),
                FairyTaleComicPage(
                    comic_page_id="page-active",
                    episode_id="episode",
                    visual_version_id="visual",
                    page_no=1,
                    layout_template="stacked_double",
                    status="confirmed",
                    image_asset_id="image",
                ),
            ]
        )
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page-active",
            panel_no=1,
            crop_rect_json={},
            character_ids_json=[],
            action="",
            state_snapshot_json={},
        )
        segment = FairyTaleNarrativeSegment(
            segment_id="segment",
            panel_id="panel",
            segment_no=1,
            subtitle_en="The frog waits.",
            subtitle_zh="青蛙在等待。",
            tts_text_en="The frog waits.",
        )
        session.add_all([panel, segment])
        session.commit()

        result = generate_comic_segment_tts(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 1
        assert calls == ["The frog waits."]


def test_segment_tts_persists_split_cues_and_generates_each_cue(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls: list[str] = []

    def provider(text: str, voice: str, speed: float, instructions: str | None = None) -> AudioBytesResult:
        calls.append(text)
        return AudioBytesResult(audio_bytes=b"audio", duration_ms=500, mime_type="audio/wav", extension=".wav")

    with Session(engine) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", settings={}))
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
            crop_rect_json={},
            character_ids_json=[],
            action="",
            state_snapshot_json={},
        )
        segment = FairyTaleNarrativeSegment(
            segment_id="segment",
            panel_id="panel",
            segment_no=1,
            subtitle_en="The little rabbit walks through the forest and looks for a warm and safe home.",
            subtitle_zh="小兔子穿过森林，寻找一个温暖又安全的家。",
            tts_text_en="The little rabbit walks through the forest and looks for a warm and safe home.",
        )
        session.add_all([page, panel, segment])
        session.commit()

        result = generate_comic_segment_tts(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            provider=provider,
        )

        assert result["generated"] == 2
        assert len(calls) == 2
        assert len(segment.subtitle_layout_json["cues"]) == 2
        assert session.query(PicturebookAsset).filter_by(asset_type="audio").count() == 2
