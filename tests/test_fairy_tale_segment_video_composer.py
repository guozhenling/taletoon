from pathlib import Path

from PIL import Image
import pytest

from taletoon.picturebook.production_models import PageTurnConfig
import taletoon.picturebook.segment_frame as segment_frame
from taletoon.picturebook.segment_frame import render_segment_frame
from taletoon.picturebook.video_composer import (
    SEGMENT_RENDERER_VERSION,
    PageTurnComposeSummary,
    SegmentRenderError,
    _segment_encoding_hash,
    build_segment_manifest,
    compose_page_turn_video,
    concat_video_segments,
    merge_persisted_fairy_tale_timeline,
    render_video_segment,
    segment_ffmpeg_command,
    validate_segment_encoding,
    validate_segment_manifest,
)


def _segment(index: int, *, audio_asset_id: str | None = None) -> dict:
    return {
        "segment_id": f"segment-{index}",
        "comic_page_id": "page-1",
        "panel_id": f"panel-{index}",
        "image_asset_id": "image-page-1",
        "audio_asset_id": audio_asset_id or f"audio-{index}",
        "image_path": f"/tmp/page-{index}.png",
        "audio_path": f"/tmp/audio-{index}.wav",
        "crop_rect": {"x": 0.25, "y": 0.0, "width": 0.25, "height": 0.5},
        "layout_template": "landscape_quad_v2",
        "duration_ms": 1200,
        "start_ms": (index - 1) * 1200,
        "end_ms": index * 1200,
        "intentional_repeat": False,
    }


def test_persisted_timeline_cannot_clear_current_asset_links() -> None:
    current = [
        {
            "segment_id": "segment-1",
            "comic_page_id": "page-1",
            "image_asset_id": "image-1",
            "image_path": "/tmp/page-1.png",
            "audio_asset_id": "audio-1",
            "audio_path": "/tmp/audio-1.wav",
        }
    ]
    persisted = [
        {
            "segment_id": "segment-1",
            "comic_page_id": None,
            "image_asset_id": None,
            "image_path": None,
            "audio_asset_id": "stale-audio",
            "audio_path": "/tmp/stale.wav",
            "start_ms": 0,
        }
    ]

    merged = merge_persisted_fairy_tale_timeline(current, persisted)

    assert merged == [
        {
            "segment_id": "segment-1",
            "comic_page_id": "page-1",
            "image_asset_id": "image-1",
            "image_path": "/tmp/page-1.png",
            "audio_asset_id": "audio-1",
            "audio_path": "/tmp/audio-1.wav",
            "start_ms": 0,
        }
    ]


def test_segment_command_has_one_frame_and_one_audio() -> None:
    command = segment_ffmpeg_command(Path("frame.png"), Path("voice.wav"), Path("segment.mp4"), duration_ms=1200)

    assert command.count("-i") == 2
    assert command[command.index("-i") + 1] == str(Path("frame.png").resolve())
    assert command[command.index("-i", command.index("-i") + 1) + 1] == str(Path("voice.wav").resolve())
    assert "-filter_complex" not in command
    assert "libx264" in command
    assert command[command.index("-threads") + 1] == "1"
    assert command[command.index("-preset") + 1] == "ultrafast"
    assert "yuv420p" in command
    assert command[-1] == str(Path("segment.mp4").resolve())


def test_segment_command_applies_voice_volume_and_optional_bgm_mix() -> None:
    command = segment_ffmpeg_command(
        Path("frame.png"),
        Path("voice.wav"),
        Path("segment.mp4"),
        duration_ms=1200,
        voice_volume=0.65,
        bgm_path=Path("music.mp3"),
        bgm_volume=0.12,
    )

    assert command.count("-i") == 3
    assert "-filter_complex" in command
    filter_complex = command[command.index("-filter_complex") + 1]
    assert "volume=0.65" in filter_complex
    assert "volume=0.12" in filter_complex
    assert "amix=inputs=2" in filter_complex


def test_segment_signature_has_captionless_renderer_revision() -> None:
    assert SEGMENT_RENDERER_VERSION == "fairy_tale_segment_media_external_srt_v1"
    assert _segment_encoding_hash() != "d47699766957fb74"


def test_render_segment_frame_does_not_call_subtitle_overlay(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (1920, 1080), "#19324a").save(source)

    def subtitle_overlay_called(*_args, **_kwargs):
        raise AssertionError("video frame rendering must not burn subtitles")

    monkeypatch.setattr(
        segment_frame,
        "overlay_picturebook_subtitle",
        subtitle_overlay_called,
        raising=False,
    )

    rendered = render_segment_frame(source_path=str(source), width=1920, height=1080)

    assert rendered


def test_manifest_preserves_crop_and_enforces_unique_audio_binding() -> None:
    manifest = build_segment_manifest([_segment(1), _segment(2)])

    assert [item["segment_id"] for item in manifest] == ["segment-1", "segment-2"]
    assert manifest[0]["crop_rect"]["x"] == 0.25
    assert manifest[0]["audio_asset_id"] != manifest[1]["audio_asset_id"]

    with pytest.raises(SegmentRenderError, match="音频资产被多个分镜复用"):
        build_segment_manifest([_segment(1, audio_asset_id="same"), _segment(2, audio_asset_id="same")])


def test_render_segment_is_idempotent_and_does_not_call_ffmpeg_for_matching_sidecar(tmp_path) -> None:
    frame = tmp_path / "frame.png"
    audio = tmp_path / "voice.wav"
    output = tmp_path / "segment.mp4"
    frame.write_bytes(b"frame")
    audio.write_bytes(b"audio")
    output.write_bytes(b"existing")
    manifest = build_segment_manifest([_segment(1)])
    output.with_suffix(".json").write_text(
        '{"renderer": "' + SEGMENT_RENDERER_VERSION + '", "signature": "' + manifest[0]["signature"] + '"}',
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    record = render_video_segment(
        manifest[0],
        frame_path=frame,
        output_path=output,
        ffmpeg_runner=calls.append,
    )

    assert calls == []
    assert record["status"] == "reused"
    assert record["video_path"] == str(output)


def test_render_segment_regenerates_existing_output_without_matching_renderer_sidecar(tmp_path) -> None:
    frame = tmp_path / "frame.png"
    audio = tmp_path / "voice.wav"
    output = tmp_path / "segment.mp4"
    frame.write_bytes(b"frame")
    audio.write_bytes(b"audio")
    output.write_bytes(b"legacy-render")
    manifest = build_segment_manifest([_segment(1)])
    output.with_suffix(".json").write_text(
        '{"signature": "' + manifest[0]["signature"] + '"}',
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def runner(command: list[str]) -> None:
        calls.append(command)
        output.write_bytes(b"external-srt-render")

    record = render_video_segment(
        manifest[0],
        frame_path=frame,
        output_path=output,
        ffmpeg_runner=runner,
    )

    assert calls
    assert record["status"] == "generated"


def test_render_segment_requires_nonempty_output(tmp_path) -> None:
    frame = tmp_path / "frame.png"
    audio = tmp_path / "voice.wav"
    output = tmp_path / "segment.mp4"
    frame.write_bytes(b"frame")
    audio.write_bytes(b"audio")

    def runner(_command: list[str]) -> None:
        output.touch()

    with pytest.raises(SegmentRenderError, match="输出文件为空"):
        render_video_segment(_segment(1), frame_path=frame, output_path=output, ffmpeg_runner=runner)


def test_concat_uses_concat_demuxer_and_ordered_manifest(tmp_path) -> None:
    first = tmp_path / "segment-1.mp4"
    second = tmp_path / "segment-2.mp4"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    output = tmp_path / "final.mp4"
    calls: list[list[str]] = []

    def runner(command: list[str]) -> None:
        calls.append(command)
        output.write_bytes(b"final")

    records = [
        {**_segment(2), "video_path": str(second), "sequence_no": 2, "encoding_hash": "same"},
        {**_segment(1), "video_path": str(first), "sequence_no": 1, "encoding_hash": "same"},
    ]
    result = concat_video_segments(records, output_path=output, ffmpeg_runner=runner)

    assert result == output
    assert calls and "-f" in calls[0] and calls[0][calls[0].index("-f") + 1] == "concat"
    assert "-filter_complex" not in calls[0]
    manifest = Path(calls[0][calls[0].index("-i") + 1]).read_text(encoding="utf-8")
    assert manifest.index(str(first)) < manifest.index(str(second))


def test_page_turn_applies_between_adjacent_segments_on_the_same_page(tmp_path) -> None:
    first = tmp_path / "segment-1.mp4"
    second = tmp_path / "segment-2.mp4"
    third = tmp_path / "segment-3.mp4"
    for path in (first, second, third):
        path.write_bytes(b"segment")
    calls: list[list[str]] = []

    def runner(command: list[str]) -> None:
        calls.append(command)
        Path(command[-1]).write_bytes(b"video")

    result = compose_page_turn_video(
        [
            {**_segment(1), "page_id": "page-1", "video_path": str(first), "sequence_no": 1, "encoding_hash": "same"},
            {**_segment(2), "page_id": "page-1", "video_path": str(second), "sequence_no": 2, "encoding_hash": "same"},
            {**_segment(3), "page_id": "page-2", "video_path": str(third), "sequence_no": 3, "encoding_hash": "same"},
        ],
        output_path=tmp_path / "final.mp4",
        page_turn=PageTurnConfig(),
        ffmpeg_runner=runner,
    )

    assert isinstance(result, PageTurnComposeSummary)
    assert result.transition_count == 2
    assert result.page_count == 2
    assert result.segment_count == 3
    assert result.segment_manifest[0]["transition_to"] == {
        "segment_id": "segment-2",
        "kind": "page_turn",
        "duration_ms": 600,
    }
    final_command = calls[-1]
    assert "xfade=transition=wipeleft:duration=0.600" in final_command[final_command.index("-filter_complex") + 1]


def test_page_turn_short_segment_falls_back_to_hard_cut_and_records_reason(tmp_path) -> None:
    first = tmp_path / "segment-1.mp4"
    second = tmp_path / "segment-2.mp4"
    for path in (first, second):
        path.write_bytes(b"segment")

    def runner(command: list[str]) -> None:
        Path(command[-1]).write_bytes(b"video")

    result = compose_page_turn_video(
        [
            {
                **_segment(1),
                "page_id": "page-1",
                "duration_ms": 300,
                "video_path": str(first),
                "sequence_no": 1,
                "encoding_hash": "same",
            },
            {
                **_segment(2),
                "page_id": "page-2",
                "duration_ms": 1200,
                "video_path": str(second),
                "sequence_no": 2,
                "encoding_hash": "same",
            },
        ],
        output_path=tmp_path / "final.mp4",
        page_turn=PageTurnConfig(),
        ffmpeg_runner=runner,
    )

    assert result.transition_count == 0
    assert result.hard_cut_count == 1
    assert result.fallback_reasons == [
        {
            "from_segment_id": "segment-1",
            "to_segment_id": "segment-2",
            "reason": "source_segment_too_short",
        }
    ]


def test_validate_segment_encoding_rejects_mismatch() -> None:
    records = [{"segment_id": "one", "encoding_hash": "a"}, {"segment_id": "two", "encoding_hash": "b"}]

    with pytest.raises(SegmentRenderError, match="编码规格不一致"):
        validate_segment_encoding(records)


def test_validate_segment_manifest_rejects_timeline_gap() -> None:
    records = [
        {**_segment(1), "sequence_no": 1, "start_ms": 0, "end_ms": 1200, "encoding_hash": "same"},
        {**_segment(2), "sequence_no": 2, "start_ms": 1300, "end_ms": 2500, "encoding_hash": "same"},
    ]

    with pytest.raises(SegmentRenderError, match="时间轴存在空隙"):
        validate_segment_manifest(records)
