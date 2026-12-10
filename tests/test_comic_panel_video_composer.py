from pathlib import Path

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
)
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.comic_panel_video_composer import (
    _render_segment_frame,
    build_bilingual_ass,
    build_bilingual_srt,
    build_comic_timeline,
    compose_comic_episode_video,
)


def test_bilingual_srt_uses_segment_timing() -> None:
    result = build_bilingual_srt(
        [{"start_ms": 0, "end_ms": 1250, "subtitle_en": "The frog jumps.", "subtitle_zh": "青蛙跳起来。"}]
    )
    assert "00:00:00,000 --> 00:00:01,250" in result
    assert "The frog jumps.\n青蛙跳起来。" in result


def test_landscape_quad_render_crops_exact_cell_without_center_fit(tmp_path) -> None:
    source = tmp_path / "quad.png"
    Image.new("RGB", (1600, 900), "white").save(source)

    rendered = _render_segment_frame(
        source_path=str(source),
        width=1600,
        height=900,
        crop_rect={"x": 0.5, "y": 0.0, "width": 0.5, "height": 0.5},
        landscape_quad=True,
    )

    with Image.open(__import__("io").BytesIO(rendered)) as image:
        assert image.size == (1600, 900)


def test_subtitle_mode_controls_srt_and_ass_text() -> None:
    timeline = [{"start_ms": 0, "end_ms": 1250, "subtitle_en": "The frog jumps.", "subtitle_zh": "青蛙跳起来。"}]

    srt = build_bilingual_srt(timeline, subtitle_mode="zh_only")
    ass = build_bilingual_ass(timeline, subtitle_mode="en_only")

    assert "青蛙跳起来。" in srt
    assert "The frog jumps." not in srt
    assert "The frog jumps." in ass
    assert "青蛙跳起来。" not in ass


def test_compose_comic_episode_video_writes_traceable_assets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    commands: list[list[str]] = []

    def runner(cmd: list[str]) -> None:
        commands.append(cmd)
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"mp4")

    with Session(engine) as session:
        image = tmp_path / "page.png"
        audio1 = tmp_path / "a1.wav"
        audio2 = tmp_path / "a2.wav"
        Image.new("RGB", (800, 1200), "white").save(image)
        audio1.write_bytes(b"audio")
        audio2.write_bytes(b"audio")
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", aspect_ratio="9:16"))
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="european_fairy_tale_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        page = FairyTaleComicPage(
            comic_page_id="comic-page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="stacked_double",
            status="confirmed",
        )
        session.add(page)
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="comic-page",
            panel_no=1,
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 0.5},
            character_ids_json=["frog_prince"],
            action="青蛙跳到井边",
            state_snapshot_json={},
        )
        session.add(panel)
        session.add_all(
            [
                FairyTaleNarrativeSegment(
                    segment_id="segment-1",
                    panel_id="panel",
                    segment_no=1,
                    subtitle_en="The frog waits.",
                    subtitle_zh="青蛙在等待。",
                    tts_text_en="The frog waits.",
                    duration_ms=1000,
                ),
                FairyTaleNarrativeSegment(
                    segment_id="segment-2",
                    panel_id="panel",
                    segment_no=2,
                    subtitle_en="The princess listens.",
                    subtitle_zh="公主认真听着。",
                    tts_text_en="The princess listens.",
                    duration_ms=1200,
                ),
                PicturebookAsset(
                    asset_id="image-asset",
                    project_id="project",
                    page_id=None,
                    asset_type="image",
                    path=str(image),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation", visual_version_id="visual", comic_page_id="comic-page"
                    ),
                ),
                PicturebookAsset(
                    asset_id="audio-1",
                    project_id="project",
                    page_id=None,
                    asset_type="audio",
                    path=str(audio1),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation",
                        visual_version_id="visual",
                        comic_page_id="comic-page",
                        panel_id="panel",
                        segment_id="segment-1",
                    ),
                ),
                PicturebookAsset(
                    asset_id="audio-2",
                    project_id="project",
                    page_id=None,
                    asset_type="audio",
                    path=str(audio2),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation",
                        visual_version_id="visual",
                        comic_page_id="comic-page",
                        panel_id="panel",
                        segment_id="segment-2",
                    ),
                ),
            ]
        )
        session.commit()

        summary = compose_comic_episode_video(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            episode_no=1,
            ffmpeg_runner=runner,
        )

        assert summary.video_path.endswith("outputs/picturebooks/project/comic-vvisual/ep01/video/final.mp4")
        assert Path(summary.subtitle_path).read_text(encoding="utf-8").count("青蛙在等待。") == 1
        assert (tmp_path / "outputs/picturebooks/project/comic-vvisual/ep01/video/timeline.json").exists()
        joined = " ".join(commands[0])
        assert commands and "trim=duration=1.000" in joined
        assert "subtitles=" not in joined
        assert "drawtext=" not in joined
        assert (tmp_path / "outputs/picturebooks/project/comic-vvisual/ep01/video/frames/segment_001.png").exists()
        video_asset = session.query(PicturebookAsset).filter_by(asset_type="video").one()
        subtitle_assets = session.query(PicturebookAsset).filter_by(asset_type="subtitle").all()
        assert video_asset.asset_metadata["renderer"] == "fairy_tale_comic_media_v1"
        assert video_asset.asset_metadata["episode_id"] == "episode"
        assert [Path(asset.path).suffix for asset in subtitle_assets] == [".srt"]


def test_comic_timeline_deduplicates_duplicate_confirmed_page_numbers(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        image = tmp_path / "page.png"
        audio = tmp_path / "a.wav"
        Image.new("RGB", (800, 1200), "white").save(image)
        audio.write_bytes(b"audio")
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", aspect_ratio="9:16"))
        for page_id in ("page-old", "page-new"):
            page = FairyTaleComicPage(
                comic_page_id=page_id,
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
            panel = FairyTaleComicPanel(
                panel_id=f"panel-{page_id}",
                comic_page_id=page_id,
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 1},
                character_ids_json=[],
                action="",
                state_snapshot_json={},
            )
            segment = FairyTaleNarrativeSegment(
                segment_id=f"segment-{page_id}",
                panel_id=panel.panel_id,
                segment_no=1,
                subtitle_en="The frog waits.",
                subtitle_zh="青蛙在等待。",
                tts_text_en="The frog waits.",
                duration_ms=1000,
            )
            session.add_all([page, panel, segment])
            session.add(
                PicturebookAsset(
                    asset_id=f"image-{page_id}",
                    project_id="project",
                    page_id=None,
                    asset_type="image",
                    path=str(image),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation", visual_version_id="visual", comic_page_id=page_id
                    ),
                )
            )
            session.add(
                PicturebookAsset(
                    asset_id=f"audio-{page_id}",
                    project_id="project",
                    page_id=None,
                    asset_type="audio",
                    path=str(audio),
                    asset_metadata=comic_asset_metadata(
                        adaptation_id="adaptation",
                        visual_version_id="visual",
                        comic_page_id=page_id,
                        panel_id=panel.panel_id,
                        segment_id=segment.segment_id,
                    ),
                )
            )
        session.commit()

        timeline = build_comic_timeline(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
        )
        assert len(timeline) == 1
        assert timeline[0]["comic_page_id"] == "page-old"


def test_rendered_segment_frame_uses_full_comic_page_not_panel_crop(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    commands: list[list[str]] = []

    def runner(cmd: list[str]) -> None:
        commands.append(cmd)
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"mp4")

    with Session(engine) as session:
        image = tmp_path / "page.png"
        audio = tmp_path / "a.wav"
        canvas = Image.new("RGB", (80, 120), "red")
        for y in range(60, 120):
            for x in range(80):
                canvas.putpixel((x, y), (0, 0, 255))
        canvas.save(image)
        audio.write_bytes(b"audio")
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word="", aspect_ratio="9:16"))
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
            crop_rect_json={"x": 0, "y": 0, "width": 1, "height": 0.5},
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
            duration_ms=1000,
        )
        session.add_all([page, panel, segment])
        session.add(
            PicturebookAsset(
                asset_id="image-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", comic_page_id="page"
                ),
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="audio-asset",
                project_id="project",
                page_id=None,
                asset_type="audio",
                path=str(audio),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    comic_page_id="page",
                    panel_id="panel",
                    segment_id="segment",
                ),
            )
        )
        session.commit()

        compose_comic_episode_video(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            episode_no=1,
            ffmpeg_runner=runner,
        )

        rendered = Image.open(
            tmp_path / "outputs/picturebooks/project/comic-vvisual/ep01/video/frames/segment_001.png"
        ).convert("RGB")
        colors = rendered.getcolors(maxcolors=1_000_000) or []
        assert any(color[2] > 180 and color[0] < 80 for _, color in colors)


def test_landscape_single_episode_keeps_full_width_and_uses_16_by_9(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)

    def runner(cmd: list[str]) -> None:
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"mp4")

    with Session(engine) as session:
        image = tmp_path / "single.png"
        audio = tmp_path / "single.wav"
        canvas = Image.new("RGB", (160, 90), "red")
        for x in range(40):
            for y in range(90):
                canvas.putpixel((x, y), (0, 255, 0))
        for x in range(120, 160):
            for y in range(90):
                canvas.putpixel((x, y), (0, 0, 255))
        canvas.save(image)
        audio.write_bytes(b"audio")
        session.add(PicturebookProject(project_id="project", title="童话", target_word="", aspect_ratio="9:16"))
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
        page = FairyTaleComicPage(
            comic_page_id="page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
            layout_template="landscape_single_v2",
            canvas_aspect_ratio="16:9",
            panel_aspect_ratio="16:9",
            status="confirmed",
        )
        panel = FairyTaleComicPanel(
            panel_id="panel",
            comic_page_id="page",
            panel_no=1,
            crop_rect_json={"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
            character_ids_json=[],
            action="",
            state_snapshot_json={},
        )
        segment = FairyTaleNarrativeSegment(
            segment_id="segment",
            panel_id="panel",
            segment_no=1,
            subtitle_en="The story continues.",
            subtitle_zh="故事继续。",
            tts_text_en="The story continues.",
            duration_ms=1000,
        )
        session.add_all([page, panel, segment])
        session.add(
            PicturebookAsset(
                asset_id="image-asset",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(image),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation", visual_version_id="visual", comic_page_id="page"
                ),
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="audio-asset",
                project_id="project",
                page_id=None,
                asset_type="audio",
                path=str(audio),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    comic_page_id="page",
                    panel_id="panel",
                    segment_id="segment",
                ),
            )
        )
        session.commit()

        compose_comic_episode_video(
            session,
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            episode_no=1,
            ffmpeg_runner=runner,
        )

        rendered = Image.open(
            tmp_path / "outputs/picturebooks/project/comic-vvisual/ep01/video/frames/segment_001.png"
        ).convert("RGB")
        colors = rendered.getcolors(maxcolors=1_000_000) or []
        video_asset = session.query(PicturebookAsset).filter_by(asset_type="video").one()
        assert rendered.size == (1920, 1080)
        assert any(color[1] > 180 and color[0] < 80 for _, color in colors)
        assert any(color[2] > 180 and color[0] < 80 for _, color in colors)
        assert video_asset.asset_metadata["resolution"] == {"width": 1920, "height": 1080}
