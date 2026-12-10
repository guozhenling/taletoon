from __future__ import annotations

from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page


def test_production_renders_read_only_progress_outputs_and_recovery_controls() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "data-production-node-progress",
        "renderNodeProgress",
        "故事规划",
        "角色设定",
        "漫画页",
        "片段配音",
        "字幕时间线",
        "视频合成",
        "质量检查",
        "data-output-language",
        "English output",
        "Chinese output",
        "output_manifest",
        "下载 MP4",
        "下载 SRT",
        "data-resume-production",
        "data-retry-production",
        "paused",
        "succeeded",
    ):
        assert marker in html


def test_production_has_no_duplicate_configuration_form() -> None:
    html = render_fairy_tale_comic_page({})

    assert "data-production-config" not in html
    assert "ft-subtitle-" not in html
    assert "ft-save-production-config" not in html
    assert html.count('id="ft-english-voice"') == 1
    assert html.count('id="ft-chinese-voice"') == 1
    assert html.count('id="ft-pacing"') == 1
