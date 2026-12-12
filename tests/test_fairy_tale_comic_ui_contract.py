from __future__ import annotations

from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page
from taletoon.api.pages.picturebooks_page import render_picturebooks_page


def test_legacy_picturebooks_page_links_to_fairy_tale_workbench() -> None:
    html = render_picturebooks_page({})

    assert "/picturebooks/fairy-tale-comic/view" in html
    assert "fairy_tale_comic_v2" not in html


def test_ui_submits_exactly_one_autonomous_json_request() -> None:
    html = render_fairy_tale_comic_page({})
    submit_handler = html.split("function submitAutonomousProduction()", 1)[1].split("function renderNodeProgress", 1)[
        0
    ]

    assert "/fairy-tale-projects/autonomous-production" in submit_handler
    assert "source_id: state.source.source_id" in submit_handler
    assert "settings: creativeSettingsPayload()" in submit_handler
    assert "JSON.stringify(body)" in submit_handler
    assert "submissionInFlight" in submit_handler
    assert "button.disabled = true" in submit_handler
    assert "/picturebooks/productions/" in submit_handler  # opens the production page
    assert "createProject" not in html
    assert "storyDraft" not in html
    assert "generateEpisodes" not in html


def test_ui_marks_a_completed_story_remake_as_an_independent_production() -> None:
    html = render_fairy_tale_comic_page({})

    assert "newProductionVersion" in html
    assert "state.newProductionVersion = Boolean(source.project_count)" in html
    assert "body.new_production_version = true" in html
    assert "body.idempotency_key = 'fairy-tale-remake:' + state.source.source_id + ':' + crypto.randomUUID()" in html


def test_ui_uses_cached_voice_catalog_and_independent_voice_controls() -> None:
    html = render_fairy_tale_comic_page({})

    assert "/fairy-tale-voices" in html
    assert "loadVoiceCatalog" in html
    assert "preview_url" in html
    assert "new Audio(previewUrl).play()" in html
    assert "english_voice" in html
    assert "chinese_voice" in html
    assert "shared_volume" in html


def test_ui_uses_canonical_voice_speed_defaults_and_gates_missing_cached_voices() -> None:
    html = render_fairy_tale_comic_page({})

    assert 'id="ft-english-speed" type="number" min="0.5" max="2" step="0.05" value="1.0"' in html
    assert 'id="ft-chinese-speed" type="number" min="0.5" max="2" step="0.05" value="1.05"' in html
    assert "speed: Number(document.getElementById('ft-english-speed').value || 1.0)" in html
    assert "speed: Number(document.getElementById('ft-chinese-speed').value || 1.05)" in html
    assert 'id="ft-english-voice" disabled' in html
    assert 'id="ft-chinese-voice" disabled' in html
    assert 'id="ft-submit-creation" disabled' in html
    assert "function voiceCatalogReady()" in html
    assert "setVoiceCatalogState(language, [], formatApiError(error" in html
    assert "updateVoiceCatalogSubmitAvailability()" in html


def test_ui_renders_escaped_structured_task_details_and_manual_failure_retry() -> None:
    html = render_fairy_tale_comic_page({})

    assert "data-production-details" in html
    assert "function taskDetailEntries(task)" in html
    assert "const errorPayload = task.error_payload || {};" in html
    assert "errorPayload.quality_result" in html
    assert "errorPayload.failure" in html
    assert "errorPayload.failure_node_ids" in html
    assert "errorPayload.retryable_node_ids" in html
    assert "task.quality_result || task.quality_gate_result || task.quality_gate" in html
    assert "task.failure_details || task.error_details || task.failure" in html
    assert "escapeHtml(typeof value === 'string' ? value : JSON.stringify(value, null, 2))" in html
    assert "function taskIsRecoverable(task)" in html
    assert "function taskHasManualRetryTarget(task)" in html
    assert "retryable_node_ids" in html
    assert "failure_node_ids" in html
    assert "renderTaskDetails(task); renderRecoveryControls(task);" in html


def test_ui_restores_legacy_episodes_tasks_videos_and_delivery_artifacts() -> None:
    html = render_fairy_tale_comic_page({})

    assert "function renderLegacyProductionStatus(data)" in html
    assert "episodes.map(episode => episode.task).filter(Boolean)" in html
    assert "state.taskId = recoverableTask ? recoverableTask.task_id : null" in html
    assert "episode.video_paths" in html
    assert "data-legacy-episode" in html
    assert "renderTaskDetails(recoverableTask || tasks[0] || {})" in html
    assert "renderLegacyProductionStatus(data); loadOutputVariants();" in html


def test_ui_keeps_error_formatting_and_source_card_accessibility() -> None:
    html = render_fairy_tale_comic_page({})

    assert "function formatApiError" in html
    assert "formatApiError(detail" in html
    assert 'role="list"' in html
    assert "document.createElement('article')" in html
    assert "openCreationSettings(source)" in html


def test_odyssey_root_opens_series_overview_and_lists_chapter_controls() -> None:
    html = render_fairy_tale_comic_page({})

    assert "data-series-overview" in html
    assert "data-series-status-filter" in html
    assert "data-chapter-continue" in html
    assert "制作进度" in html and "分镜与角色" in html and "交付物" in html


def test_odyssey_ui_uses_mounted_series_api_and_has_actionable_character_preparation() -> None:
    html = render_fairy_tale_comic_page({})

    assert "const seriesBase = '/picturebooks/fairy-tale-series'" in html
    assert "查看角色设定状态" in html
    assert "当前视觉版本已锁定，不能从此页面直接生成或审核角色设定" in html
    assert "选择可编辑视觉版本后完成生成设定板并确认角色视觉设定" in html


def test_ui_submits_chapter_or_full_series_automatic_task_once_and_shows_task_id() -> None:
    html = render_fairy_tale_comic_page({})
    automatic_js = html.split("function submitAutomaticProduction", 1)[1].split("function renderAutomaticTask", 1)[0]

    for marker in (
        "/chapters/",
        "/automatic-production",
        "scope === 'full_series'",
        "automaticSubmissionInFlight",
        "button.disabled = true",
        "state.automaticTaskId = data.task_id",
        "任务已提交：' + data.task_id",
    ):
        assert marker in automatic_js

    assert "function submitAutonomousProduction" in html


def test_ui_restores_automatic_task_from_details_api_after_refresh() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "function loadAutomaticTask",
        "'/picturebooks/fairy-tale-automatic-production/'",
        "new URLSearchParams(window.location.search)",
        "automaticTaskId",
        "pollAutomaticTask",
        "renderAutomaticTask(data)",
    ):
        assert marker in html

    assert "function restoreAutomaticTaskFromUrl" in html


def test_ui_controls_automatic_task_and_formats_non_json_errors_in_chinese() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "'/pause'",
        "'/resume'",
        "'/retry'",
        "data-auto-retry-target",
        "const responseText = await response.text()",
        "function formatApiError",
        "String(value == null ? '' : value)",
        "JSON.stringify(value, null, 2)",
        "const NON_JSON_ERROR_FALLBACK = '服务返回了无法解析的错误，请查看任务详情';",
        "function hasChineseText(value)",
        "自动生产任务处理失败，请稍后重试。",
    ):
        assert marker in html

    assert "text === '[' + 'object Object]'" in html


def test_ui_localizes_statuses_and_supports_accessible_reduced_motion() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "const automaticStatusLabels =",
        "automaticStatusLabels[status] || '未知状态'",
        "automaticStatusLabels[node.status] || '未知状态'",
        "prefers-reduced-motion: reduce",
        ":focus-visible",
    ):
        assert marker in html


def test_ui_routes_legacy_and_advanced_errors_through_safe_formatter() -> None:
    html = render_fairy_tale_comic_page({})

    assert "error.message || '故事来源加载失败。'" not in html
    assert "error.message || '恢复旧项目失败。'" not in html
    assert "formatApiError(error, '生成角色三视图失败。')" in html
    assert "formatApiError(error, '恢复旧项目失败。')" in html


def test_ui_renders_bounded_safe_automatic_task_event_details() -> None:
    html = render_fairy_tale_comic_page({})

    for marker in (
        "function safeEventDetails(value)",
        "const events = Array.isArray(task.events) ? task.events.slice(-20) : [];",
        "event.stage",
        "event.message",
        "event.level",
        "event.details",
        "slice(0, 8)",
        "暂无事件详情",
    ):
        assert marker in html
