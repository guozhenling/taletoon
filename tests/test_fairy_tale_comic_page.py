from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page


def test_source_rows_have_status_filter_pagination_and_project_actions() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        'id="ft-story-status"',
        'id="ft-page-size"',
        'id="ft-page-previous"',
        'id="ft-page-next"',
        "data-source-expand",
        "data-source-primary",
        "data-project-detail",
        "继续制作",
        "新建制作",
    ):
        assert marker in html


def test_settings_form_has_the_unified_creative_controls() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        'id="ft-selected-source"',
        'id="ft-pacing"',
        'id="ft-adaptation-strength"',
        'id="ft-visual-style-preset"',
        'id="ft-english-voice"',
        'id="ft-chinese-voice"',
        'id="ft-english-speed"',
        'id="ft-chinese-speed"',
        'id="ft-shared-volume"',
        'id="ft-bgm-enabled"',
        'id="ft-bgm-asset-id"',
        "固定 16:9 横屏",
        "高级设置",
    ):
        assert marker in html

    assert "ft-age-range" not in html
    assert "ft-narration-language" not in html
    assert "ft-aspect-ratio" not in html


def test_normal_flow_confirmation_and_subtitle_controls_are_removed() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "确认计划并进入角色设定",
        "确认角色设定并生成漫画页",
        "确认全部漫画页并进入生产",
        "ft-subtitle-mode",
        "ft-subtitle-style",
        "ft-subtitle-position",
        "ft-subtitle-font-size",
        "ft-save-production-config",
    ):
        assert marker not in html


def test_page_preserves_source_detail_and_project_detail_entry() -> None:
    html = render_fairy_tale_comic_page({})

    assert 'id="ft-source-detail"' in html
    assert "source_beats" in html
    assert "characters" in html
    assert "resumeLegacyProject" in html
    assert "production-status" in html
    assert "find(item => item.project_id === button.dataset.projectDetail)" in html
    assert "project.task_id || project.autonomous_task_id" in html


def test_page_renders_chinese_only_cover_download_from_readable_delivery() -> None:
    html = render_fairy_tale_comic_page({})

    assert "下载封面" in html
    assert "cover_url" in html


def test_page_exposes_page_turn_presets_and_recompose_control() -> None:
    html = render_fairy_tale_comic_page({})

    assert 'id="ft-page-turn-preset"' in html


def test_page_exposes_chinese_srt_revision_upload_flow() -> None:
    html = render_fairy_tale_comic_page({})

    assert 'id="ft-srt-revision-file"' in html
    assert 'id="ft-srt-revision-speed"' in html
    assert "import-srt" in html
    assert "importChineseSrtRevision" in html
    assert 'value="gentle_book"' in html
    assert 'value="standard_book"' in html
    assert 'value="brisk_book"' in html
    assert 'id="ft-page-turn-sound-enabled" type="checkbox"' in html
    assert 'id="ft-recompose-page-turn" disabled' in html
    assert "function recomposePageTurn()" in html
    assert "/recompose" in html
    assert "下载 MP4" in html
    assert "下载 SRT" in html


def test_page_labels_the_five_future_delivery_artifacts() -> None:
    html = render_fairy_tale_comic_page({})

    for label in (
        "下载英文无字幕 MP4",
        "下载中文无字幕 MP4",
        "下载中文字幕 MP4",
        "下载英文 SRT",
        "下载中文 SRT",
        "english_video_url",
        "chinese_captioned_video_url",
    ):
        assert label in html


def test_fairy_tale_comic_page_route_serves_html(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))

    from taletoon.api.picturebook_routes import router as picturebook_router

    app = FastAPI()
    app.include_router(fairy_tale_router)
    app.include_router(picturebook_router)
    client = TestClient(app)

    response = client.get("/picturebooks/fairy-tale-comic/view")

    assert response.status_code == 200
    assert "童话漫画" in response.text


def test_odyssey_series_workbench_has_overview_and_chapter_gates() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "data-series-overview",
        "data-series-status-filter",
        "data-series-chapters",
        "data-chapter-continue",
        "data-chapter-character-preparation",
        'data-chapter-tab="progress"',
        'data-chapter-tab="storyboard"',
        'data-chapter-tab="deliveries"',
        "制作进度",
        "分镜与角色",
        "交付物",
        "等待角色审核",
        "生成中",
        "已完成",
        "继续制作",
    ):
        assert marker in html


def test_odyssey_workbench_continuation_selects_character_gate_and_delivery_default() -> None:
    html = render_fairy_tale_comic_page({})

    assert "const seriesBase = '/picturebooks/fairy-tale-series'" in html
    assert "/chapters/" in html
    assert "/continue" in html
    assert "missing_forms" in html
    assert "status === 'completed'" in html
    assert "deliveries" in html


def test_odyssey_workbench_resumes_pending_supplemental_visual_version() -> None:
    html = render_fairy_tale_comic_page({})

    assert "['draft', 'approved'].includes(item.status)" in html
    assert "missingForms.every" in html
    assert "pending_visual_version_id" in html
    assert "绑定补充角色设定" in html
    assert "缺少三视图资产" in html


def test_odyssey_chapter_detail_exposes_complete_review_and_production_actions() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "确认本章故事与分镜计划",
        "创建角色设定板",
        "生成角色三视图",
        "确认角色视觉设定",
        "生成本章漫画页规划",
        "确认全部漫画页",
        "生产本章",
        "storyboard/accept",
        "visual-versions",
        "comic-page-plan",
        "comic-pages",
        "chapters/",
    ):
        assert marker in html


def test_odyssey_workbench_formats_non_json_api_errors() -> None:
    html = render_fairy_tale_comic_page({})

    assert "const responseText = await response.text()" in html
    assert "Unexpected token" not in html


def test_odyssey_workbench_maps_non_json_errors_to_chinese_fallbacks() -> None:
    html = render_fairy_tale_comic_page({})

    assert "const NON_JSON_ERROR_FALLBACK = '服务返回了无法解析的错误，请查看任务详情';" in html
    assert "function hasChineseText(value)" in html
    assert "return hasChineseText(text) ? text : fallback || NON_JSON_ERROR_FALLBACK;" in html
    assert "const fallback = parsedResponse ? '自动生产任务处理失败，请稍后重试。' : NON_JSON_ERROR_FALLBACK;" in html


def test_odyssey_workbench_renders_bounded_automatic_task_events() -> None:
    html = render_fairy_tale_comic_page({})

    assert "function safeEventDetails(value)" in html
    assert "const events = Array.isArray(task.events) ? task.events.slice(-20) : [];" in html
    for marker in ("event.stage", "event.message", "event.level", "event.details"):
        assert marker in html
    assert "暂无事件详情" in html


def test_odyssey_chapter_detail_keeps_review_actions_inside_series_workbench() -> None:
    html = render_fairy_tale_comic_page({})
    series_start = html.index('<section class="ft-panel ft-series-workbench"')
    series_body = html[series_start:]

    assert "data-chapter-review-actions" in series_body
    assert "data-chapter-review-actions" not in html[:series_start]


def test_odyssey_workbench_renders_project_setup_and_task_center_next_action() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "project_setup",
        "series_project_setup",
        "task_id",
        "下一步",
        "任务中心",
        "规划与项目准备",
    ):
        assert marker in html
    assert "function setSeriesStatus(message, kind)" in html
    assert "setSeriesStatus('规划与项目准备任务已提交：'" in html
    assert "/chapters/" in html and "/storyboard" in html
    assert "loadChapterStoryboard(chapter.chapter_key)" in html


def test_odyssey_character_preparation_action_exposes_existing_visual_version_state() -> None:
    html = render_fairy_tale_comic_page({})

    assert "data-character-form-action" in html
    assert "查看角色设定状态" in html
    assert "target.project_id" in html
    assert "'/picturebooks/' + encodeURIComponent(target.project_id) + '/visual-versions'" in html
    assert "当前视觉版本已锁定，不能从此页面直接生成或审核角色设定" in html
    assert "选择可编辑视觉版本后完成生成设定板并确认角色视觉设定" in html


def test_odyssey_workbench_makes_automatic_production_the_default_entry() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "data-automatic-workbench",
        "data-auto-chapter-start",
        "data-auto-series-start",
        "自动制作本章",
        "自动制作全部章节",
        "data-auto-pause",
        "data-auto-resume",
        "data-auto-retry",
        "data-auto-details",
        "查看任务详情",
        "诊断/人工修复",
    ):
        assert marker in html

    assert "data-chapter-review-actions" in html
    assert "data-diagnostic-actions" in html


def test_automatic_task_snapshot_renders_observable_progress_fields() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "data-auto-task-id",
        "data-auto-current-chapter",
        "data-auto-current-stage",
        "data-auto-progress",
        "data-auto-concurrency",
        "data-auto-retries",
        "data-auto-failure",
        "data-auto-next-action",
        "data-auto-artifacts",
        "current_chapter",
        "current_stage",
        "artifact_summary",
    ):
        assert marker in html
