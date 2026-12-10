import pytest

from taletoon.workbench.picturebook_support import _raise_if_picturebook_stage_failed


def test_full_pipeline_stops_after_image_failures() -> None:
    with pytest.raises(RuntimeError, match="图片阶段失败"):
        _raise_if_picturebook_stage_failed(
            "图片阶段",
            {"generated": 2, "failed": 1, "skipped": 0},
            "配音阶段",
        )


def test_full_pipeline_stops_after_tts_failures() -> None:
    with pytest.raises(RuntimeError, match="配音阶段失败"):
        _raise_if_picturebook_stage_failed(
            "配音阶段",
            {"generated": 1, "failed": 3, "skipped": 0, "failed_pages": [2, 3, 4]},
            "视频合成阶段",
        )


def test_stage_gate_allows_clean_stage() -> None:
    _raise_if_picturebook_stage_failed(
        "图片阶段",
        {"generated": 4, "failed": 0, "skipped": 0},
        "配音阶段",
    )
