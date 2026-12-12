from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")
Browser = playwright_api.Browser
Page = playwright_api.Page
Playwright = playwright_api.Playwright
sync_playwright = playwright_api.sync_playwright

from taletoon.api.pages.fairy_tale_comic_page import render_fairy_tale_comic_page  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_BROWSER_UI_TESTS") != "1",
    reason="set RUN_BROWSER_UI_TESTS=1 to run mocked Playwright UI coverage",
)

_SOURCE = {
    "source_id": "red-riding-hood",
    "title_zh": "小红帽",
    "title_en": "Little Red Riding Hood",
    "summary": "A source-approved story.",
}
_CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_browser(playwright: Playwright) -> Browser:
    candidates = (Path(playwright.chromium.executable_path), _CHROME_PATH)
    executable = next((path for path in candidates if path.is_file()), None)
    if executable is None:
        pytest.skip("a Playwright Chromium browser or Google Chrome is required for browser UI tests")
    return playwright.chromium.launch(executable_path=str(executable), headless=True)


@pytest.fixture
def browser_page() -> Iterator[Page]:
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        page = browser.new_page()
        try:
            yield page
        finally:
            browser.close()


def _install_api_stub(page: Page, responses: dict[str, Any], submissions: list[dict[str, Any]]) -> None:
    def handle(route) -> None:
        request = route.request
        path = urlparse(request.url).path
        if request.method == "POST" and path.endswith("/autonomous-production"):
            submissions.append(json.loads(request.post_data or "{}"))
        payload = responses.get(path, {"detail": f"unexpected request: {path}"})
        status = 200 if path in responses else 404
        route.fulfill(status=status, content_type="application/json", body=json.dumps(payload))

    page.route("**/picturebooks/**", handle)
    page.route("**/workbench/**", handle)


def _load_page(page: Page) -> None:
    html = render_fairy_tale_comic_page({}).replace("<head>", '<head><base href="http://fairy-tale.test/" />', 1)
    page.set_content(html)


def _open_settings(page: Page) -> None:
    _load_page(page)
    create_button = page.locator("[data-source-primary]").first
    create_button.wait_for()
    create_button.click()
    page.locator("#ft-submit-creation").wait_for()


def _default_responses(*, voices: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {
        "/picturebooks/fairy-tale-sources": {"sources": [_SOURCE]},
        "/picturebooks/fairy-tale-projects": {"projects": []},
        "/picturebooks/fairy-tale-voices": {"voices": voices or []},
        "/picturebooks/fairy-tale-projects/autonomous-production": {
            "project_id": "project-1",
            "task_id": "task-1",
        },
        "/workbench/tasks/task-1": {
            "task_id": "task-1",
            "status": "succeeded",
            "child_progress": {"by_type": {}, "failure_node_ids": []},
        },
        "/picturebooks/project-1/delivery-variants": {"variants": []},
    }


def test_browser_submits_canonical_voice_speed_defaults_once(browser_page: Page) -> None:
    responses = _default_responses(
        voices=[
            {"voice_id": "nova", "language": "en", "label": "Nova", "preview_url": "/en.mp3"},
            {"voice_id": "shimmer", "language": "zh", "label": "Shimmer", "preview_url": "/zh.mp3"},
        ]
    )
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _open_settings(browser_page)
    browser_page.locator("#ft-english-voice option[value='nova']").wait_for(state="attached")
    browser_page.evaluate(
        """() => {
            const button = document.getElementById('ft-submit-creation');
            button.click();
            button.click();
        }"""
    )
    browser_page.wait_for_function("document.querySelector('[data-state=production]').hidden === false")

    assert len(submissions) == 1
    assert submissions[0]["settings"]["english_voice"]["speed"] == 0.85
    assert submissions[0]["settings"]["chinese_voice"]["speed"] == 0.85


@pytest.mark.parametrize("catalog", ([], None), ids=("empty", "request-error"))
def test_browser_blocks_submit_when_cached_voice_catalog_is_unavailable(
    browser_page: Page, catalog: list[dict[str, str]] | None
) -> None:
    responses = _default_responses()
    if catalog is None:
        responses.pop("/picturebooks/fairy-tale-voices")
    else:
        responses["/picturebooks/fairy-tale-voices"] = {"voices": catalog}
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _open_settings(browser_page)
    browser_page.wait_for_timeout(50)
    assert browser_page.locator("#ft-english-voice").is_disabled()
    assert browser_page.locator("#ft-chinese-voice").is_disabled()
    assert browser_page.locator("#ft-submit-creation").is_disabled()
    assert browser_page.locator("[data-voice-catalog-status='en']").inner_text()
    assert browser_page.locator("[data-voice-catalog-status='zh']").inner_text()

    assert submissions == []


def test_browser_allows_submit_when_voices_have_no_cached_preview(browser_page: Page) -> None:
    responses = _default_responses(
        voices=[
            {"voice_id": "coral", "language": "en", "label": "Coral", "preview_url": ""},
            {"voice_id": "shimmer", "language": "zh", "label": "Shimmer", "preview_url": ""},
        ]
    )
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _open_settings(browser_page)
    browser_page.locator("#ft-english-voice option[value='coral']").wait_for(state="attached")
    assert browser_page.locator("#ft-submit-creation").is_enabled()
    assert browser_page.locator("[data-preview-voice='en']").is_disabled()
    assert "seed_fairy_tale_voice_previews" in browser_page.locator("[data-voice-catalog-status='en']").inner_text()

    browser_page.locator("#ft-submit-creation").click()
    browser_page.wait_for_timeout(100)
    assert submissions and submissions[0]["settings"]["english_voice"]["voice"] == "coral"


@pytest.mark.parametrize("status", ("paused", "succeeded"))
def test_browser_renders_escaped_structured_quality_details(browser_page: Page, status: str) -> None:
    responses = _default_responses(
        voices=[
            {"voice_id": "nova", "language": "en", "label": "Nova", "preview_url": "/en.mp3"},
            {"voice_id": "shimmer", "language": "zh", "label": "Shimmer", "preview_url": "/zh.mp3"},
        ]
    )
    responses["/workbench/tasks/task-1"] = {
        "task_id": "task-1",
        "status": status,
        "child_progress": {
            "by_type": {},
            "failure_node_ids": [],
            "retryable_node_ids": [],
        },
        "error_payload": {
            "failure_node_ids": ["quality-check"],
            "retryable_node_ids": ["quality-check"] if status == "paused" else [],
            "remediation": "Repair the source constraints.",
            "quality_result": {
                "blocked": status == "paused",
                "issues": [{"reason": "<unsafe-quality-detail>"}],
            },
            "failure": {
                "node_key": "quality-check",
                "message": "<unsafe-failure-detail>",
            },
        },
    }
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _open_settings(browser_page)
    browser_page.locator("#ft-english-voice option[value='nova']").wait_for(state="attached")
    browser_page.locator("#ft-submit-creation").click()
    details = browser_page.locator("[data-production-details]")
    details.wait_for()
    assert "<unsafe-quality-detail>" in details.inner_text()
    assert "<unsafe-failure-detail>" in details.inner_text()
    assert "&lt;unsafe-quality-detail&gt;" in details.inner_html()
    assert "quality-check" in details.inner_text()
    assert details.locator("unsafe-quality-detail").count() == 0
    assert browser_page.locator("[data-resume-production]").is_visible() is (status == "paused")


def test_browser_resumes_legacy_project_with_tasks_outputs_and_recovery(browser_page: Page) -> None:
    responses = _default_responses()
    responses["/picturebooks/fairy-tale-projects"] = {
        "projects": [{"project_id": "legacy-project", "title": "Legacy <Story>"}]
    }
    responses["/picturebooks/fairy-tale-projects/legacy-project/production-status"] = {
        "project_id": "legacy-project",
        "status": "confirmed",
        "episodes": [
            {
                "episode_no": 1,
                "episode_id": "episode-1",
                "title": "Legacy <Episode>",
                "frame_count": 4,
                "page_count": 2,
                "comic_page_count": 1,
                "task": {
                    "task_id": "legacy-task",
                    "status": "paused",
                    "child_progress": {
                        "by_type": {},
                        "failure_node_ids": ["tts-1"],
                        "retryable_node_ids": ["tts-1"],
                    },
                    "error_message": "<legacy failure>",
                    "error_payload": {
                        "failure_node_ids": ["tts-1"],
                        "retryable_node_ids": ["tts-1"],
                        "remediation": "Retry the failed node.",
                        "failure": {"message": "<legacy detail>"},
                    },
                },
                "video_paths": ["/controlled/legacy.mp4"],
                "ready": True,
            }
        ],
    }
    responses["/picturebooks/legacy-project/delivery-variants"] = {
        "variants": [
            {
                "language": "en",
                "status": "succeeded",
                "output_manifest": {
                    "episodes": {
                        "1": {
                            "nodes": {
                                "video_compose": {"artifact_ids": ["legacy-video"]},
                                "subtitle_timeline": {"artifact_ids": ["legacy-subtitle"]},
                            }
                        }
                    }
                },
            }
        ]
    }
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _load_page(browser_page)
    resume = browser_page.locator("[data-resume-project='legacy-project']")
    resume.wait_for()
    resume.click()
    details = browser_page.locator("[data-production-details]")
    details.wait_for()
    assert "Legacy <Episode>" in browser_page.locator("#ft-production-list").inner_text()
    assert "<legacy detail>" in details.inner_text()
    assert "&lt;legacy detail&gt;" in details.inner_html()
    assert browser_page.locator("[data-resume-production]").is_visible()
    assert browser_page.locator("#ft-output-cards a[href$='/legacy-video/file']").count() == 1


def test_browser_resumes_autonomous_project_by_polling_parent_task(browser_page: Page) -> None:
    responses = _default_responses()
    responses["/picturebooks/fairy-tale-projects"] = {
        "projects": [
            {"project_id": "autonomous-project", "title": "Autonomous <Story>", "autonomous_task_id": "auto-task"}
        ]
    }
    responses["/workbench/tasks/auto-task"] = {
        "task_id": "auto-task",
        "status": "running",
        "stage": "story_plan",
        "progress_message": "正在执行故事规划",
        "child_progress": {"by_type": {}, "failure_node_ids": []},
    }
    submissions: list[dict[str, Any]] = []
    _install_api_stub(browser_page, responses, submissions)

    _load_page(browser_page)
    resume = browser_page.locator("[data-resume-project='autonomous-project']")
    resume.wait_for()
    resume.click()
    browser_page.locator("#ft-production-summary").wait_for()
    browser_page.wait_for_function(
        "document.getElementById('ft-production-summary').textContent.includes('正在执行故事规划')"
    )
    assert "正在执行故事规划" in browser_page.locator("#ft-production-summary").inner_text()
    assert not submissions
